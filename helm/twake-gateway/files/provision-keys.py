#!/usr/bin/env python3
"""Enregistre les clés des applications dans une passerelle LiteLLM et les maintient conformes aux valeurs du chart.

Bibliothèque standard seulement, pour qu'il s'exécute dans l'image de la passerelle elle-même. Lancé par le Job du
chart après chaque installation et chaque mise à jour ; voir helm/twake-gateway/README.md.

    provision-keys.py CONFIG.json

CONFIG.json est rendu par le chart :

    base_url      où la passerelle répond (son Service)
    managed_by    la marque mise dans les métadonnées des clés que ce script enregistre ; il ne renouvelle
                  et ne supprime que les clés qui la portent, et ne met à jour que celles-là ou une clé du
                  même alias et de la même valeur, à laquelle il ajoute alors la marque
    prune         supprimer les clés qui portent la marque et ne sont plus listées
    wait_seconds  combien de temps attendre que la passerelle soit prête
    poll_seconds  facultatif : secondes entre deux contrôles de disponibilité (5 par défaut) ; le chart ne le
                  définit pas, les tests le définissent
    keys          [{alias, service, models, env}] : `env` nomme la variable d'environnement qui contient
                  la valeur de la clé

La clé maître est dans LITELLM_MASTER_KEY. Les valeurs des clés ne sont jamais écrites dans la sortie.

Ce que LiteLLM fait de chaque appel ci-dessous a été lu dans litellm v1.102.1,
litellm/proxy/management_endpoints/key_management_endpoints.py : /key/list (list_keys),
/key/generate (generate_key_fn), /key/update (update_key_fn), /key/delete (delete_key_fn). Les champs que le script
envoie figurent dans le document OpenAPI de cette version, comme le demande CONTRIBUTING.md : la recette kind les
contrôle dans le document de la passerelle déployée (helm/tests/kind/run.sh, scenario_keys).
"""

import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# Une clé créée pour les applications peut appeler les routes des modèles et rien d'autre : aucune gestion des clés,
# des utilisateurs ou des équipes.
# LiteLLM stocke key_type "llm_api" sous la forme de ces allowed_routes (handle_key_type dans
# key_management_endpoints.py).
KEY_TYPE = "llm_api"
ALLOWED_ROUTES = ["llm_api_routes"]
# LiteLLM refuse une clé personnalisée qui ne commence pas par ce préfixe ou qui est plus courte que
# MINIMUM_CUSTOM_KEY_LENGTH (16).
KEY_PREFIX = "sk-"
KEY_MIN_LENGTH = 16
PAGE_SIZE = 100  # le=100 sur /key/list
REQUEST_TIMEOUT = 30


class Failure(Exception):
    """Quelque chose à corriger à la main ; le message dit quoi."""


def hash_key(value):
    """Le jeton que LiteLLM enregistre pour une clé : litellm.proxy.utils.hash_token."""
    return hashlib.sha256(value.encode()).hexdigest()


def parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode(errors="replace")


class Gateway:
    def __init__(self, base_url, master_key, secrets):
        self.base_url = base_url.rstrip("/")
        self.master_key = master_key
        self.secrets = [secret for secret in secrets if secret]

    def scrub(self, text):
        """Aucun message d'erreur ne doit porter de clé, quoi que LiteLLM renvoie en écho."""
        for secret in self.secrets:
            text = text.replace(secret, "***")
        return text

    def call(self, method, path, body=None, query=None, bearer="master"):
        """Renvoie (statut, corps décodé). Les erreurs réseau sont levées : l'appelant décide s'il faut réessayer."""
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method)
        if bearer is not None:
            request.add_header("Authorization", "Bearer " + (self.master_key if bearer == "master" else bearer))
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                return response.status, parse(response.read())
        except urllib.error.HTTPError as error:
            return error.code, parse(error.read())

    def must(self, what, method, path, body=None, query=None):
        """Un appel avec la clé maître qui doit répondre 200."""
        try:
            status, answer = self.call(method, path, body=body, query=query)
        except OSError as error:
            raise Failure("%s: the gateway does not answer (%s)" % (what, type(error).__name__))
        if status != 200:
            raise Failure("%s: HTTP %d, %s" % (what, status, self.scrub(json.dumps(answer))[:300]))
        return answer


def wait_until_ready(gateway, wait_seconds, poll_seconds):
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            status, _ = gateway.call("GET", "/health/readiness", bearer=None)
            reason = "HTTP %d" % status
            if status == 200:
                return
        except OSError as error:
            reason = type(error).__name__
        if time.monotonic() >= deadline:
            raise Failure("the gateway is not ready after %d s (%s)" % (wait_seconds, reason))
        time.sleep(poll_seconds)


def list_keys(gateway):
    keys, page = [], 1
    while True:
        answer = gateway.must(
            "listing the keys", "GET", "/key/list",
            query={"page": page, "size": PAGE_SIZE, "return_full_object": "true"},
        )
        keys += answer["keys"]
        if page >= answer.get("total_pages", 1):
            return keys
        page += 1


def read_config(path, environ):
    with open(path) as handle:
        config = json.load(handle)
    values, problems, aliases = {}, [], set()
    for app in config["keys"]:
        alias = app["alias"]
        if alias in aliases:
            problems.append("%s is listed twice" % alias)
        aliases.add(alias)
        value = environ.get(app["env"], "")
        if not value.startswith(KEY_PREFIX) or len(value) < KEY_MIN_LENGTH:
            problems.append(
                "the key of %s must start with %s and have at least %d characters (variable %s)"
                % (alias, KEY_PREFIX, KEY_MIN_LENGTH, app["env"])
            )
        values[alias] = value
    if problems:
        raise Failure("; ".join(problems))
    return config, values


def desired_metadata(app, config):
    return {"service": app["service"], "managed_by": config["managed_by"]}


def is_ours(key, config):
    return (key.get("metadata") or {}).get("managed_by") == config["managed_by"]


def drift(key, app, config):
    """Ce qui diffère entre une clé enregistrée et les valeurs : les noms des champs à mettre à jour."""
    metadata = key.get("metadata") or {}
    wanted = desired_metadata(app, config)
    fields = []
    if any(metadata.get(name) != value for name, value in wanted.items()):
        fields.append("metadata")
    if sorted(key.get("models") or []) != sorted(app["models"]):
        fields.append("models")
    if list(key.get("allowed_routes") or []) != ALLOWED_ROUTES:
        fields.append("allowed_routes")
    return fields


def plan(config, values, registered):
    """Décide de tout avant de rien changer, pour qu'un refus laisse la passerelle comme elle était."""
    by_alias = {key.get("key_alias"): key for key in registered if key.get("key_alias")}
    by_token = {key["token"]: key for key in registered}
    steps, problems = [], []
    for app in config["keys"]:
        alias, token = app["alias"], hash_key(values[app["alias"]])
        key, holder = by_alias.get(alias), by_token.get(token)
        if holder is not None and holder.get("key_alias") != alias:
            problems.append(
                "the value of the key of %s is already registered as %r" % (alias, holder.get("key_alias"))
            )
        elif key is None:
            steps.append(("create", app, None))
        elif key["token"] == token:
            fields = drift(key, app, config)
            steps.append(("update", app, key) if fields else ("keep", app, key))
        elif is_ours(key, config):
            steps.append(("rotate", app, key))
        else:
            problems.append(
                "a key named %r exists that this chart did not register, and its value is not the one given: "
                "delete it, or rename the app" % alias
            )
    if config.get("prune", True):
        listed = {app["alias"] for app in config["keys"]}
        for key in registered:
            if is_ours(key, config) and key.get("key_alias") not in listed:
                steps.append(("prune", None, key))
    if problems:
        raise Failure("; ".join(problems))
    return steps


def create(gateway, app, value, config):
    gateway.must(
        "creating the key of %s" % app["alias"], "POST", "/key/generate",
        body={
            "key": value,
            "key_alias": app["alias"],
            "key_type": KEY_TYPE,
            "models": app["models"],
            "metadata": desired_metadata(app, config),
        },
    )


def update(gateway, app, key, config):
    # metadata est remplacé en entier par /key/update (prepare_metadata_fields) : garder ce que LiteLLM y a mis.
    metadata = dict(key.get("metadata") or {})
    metadata.update(desired_metadata(app, config))
    gateway.must(
        "updating the key of %s" % app["alias"], "POST", "/key/update",
        body={
            "key": key["token"],
            "metadata": metadata,
            "models": app["models"],
            "allowed_routes": ALLOWED_ROUTES,
        },
    )


def delete(gateway, key):
    gateway.must("deleting the key %r" % key.get("key_alias"), "POST", "/key/delete", body={"keys": [key["token"]]})


def apply(gateway, config, values, steps):
    counts = {"create": 0, "update": 0, "rotate": 0, "keep": 0, "prune": 0}
    for action, app, key in steps:
        counts[action] += 1
        if action == "create":
            create(gateway, app, values[app["alias"]], config)
        elif action == "update":
            update(gateway, app, key, config)
        elif action == "rotate":
            # L'alias est unique parmi toutes les clés : on supprime d'abord l'ancienne.
            delete(gateway, key)
            create(gateway, app, values[app["alias"]], config)
        elif action == "prune":
            delete(gateway, key)
        name = app["alias"] if app else key.get("key_alias")
        print("%s %s" % ({"create": "created", "update": "updated", "rotate": "rotated", "keep": "unchanged",
                          "prune": "deleted"}[action], name), flush=True)
    return counts


def verify(gateway, config, values):
    """Chaque clé répond sur une route des modèles, ce que l'application fera avec elle."""
    refused = []
    for app in config["keys"]:
        try:
            status, _ = gateway.call("GET", "/v1/models", bearer=values[app["alias"]])
        except OSError as error:
            refused.append("%s (%s)" % (app["alias"], type(error).__name__))
            continue
        if status != 200:
            refused.append("%s (HTTP %d)" % (app["alias"], status))
    if refused:
        raise Failure("these keys do not answer on /v1/models: " + ", ".join(refused))


def main(argv, environ):
    if len(argv) != 2:
        print("usage: provision-keys.py CONFIG.json", file=sys.stderr)
        return 2
    gateway = None
    try:
        config, values = read_config(argv[1], environ)
        master_key = environ.get("LITELLM_MASTER_KEY", "")
        if not master_key:
            raise Failure("LITELLM_MASTER_KEY is not set")
        gateway = Gateway(config["base_url"], master_key, [master_key, *values.values()])
        wait_until_ready(gateway, config.get("wait_seconds", 0), config.get("poll_seconds", 5))
        steps = plan(config, values, list_keys(gateway))
        counts = apply(gateway, config, values, steps)
        verify(gateway, config, values)
    except Failure as failure:
        message = str(failure)
        print("error: " + (gateway.scrub(message) if gateway else message), file=sys.stderr, flush=True)
        return 1
    print(
        "done: %(create)d created, %(update)d updated, %(rotate)d rotated, %(keep)d unchanged, %(prune)d deleted"
        % counts,
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv, os.environ))
