"""Le script d'enregistrement des clés du chart, lancé comme le Job le lance, contre un LiteLLM factice.

Le LiteLLM factice répond aux routes que le script emploie comme le fait litellm v1.102.1
(litellm/proxy/management_endpoints/key_management_endpoints.py : list_keys, generate_key_fn, update_key_fn,
delete_key_fn) : alias uniques, clé personnalisée qui commence par sk- et compte 16 caractères au moins, jeton qui
est le sha256 de la clé, métadonnées remplacées en entier par une mise à jour, 100 clés au plus par page. L'exécution
contre le vrai LiteLLM est dans helm/tests/kind.

    python3 -I -m unittest discover -s helm/tests/unit
"""

import hashlib
import http.server
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.environ.get("PROVISION_KEYS_SCRIPT") or os.path.join(
    HERE, "..", "..", "twake-gateway", "files", "provision-keys.py"
)

MASTER = "sk-master-0123456789abcdef"
MARK = "twake-gateway:test"
ASSISTANT = "sk-assistant-0123456789ab"
MAIL = "sk-mail-0123456789abcdef"


def sha256(value):
    return hashlib.sha256(value.encode()).hexdigest()


class FakeLiteLLM:
    def __init__(self):
        self.rows = {}  # jeton -> ce que /key/list renvoie pour la clé
        self.calls = []  # (méthode, chemin) de chaque requête, dans l'ordre
        self.not_ready = 0  # sondes de disponibilité encore à refuser
        self.refuse_on_models = set()  # jetons que /v1/models refuse
        self.fail_generate = False  # répondre à /key/generate par une erreur qui renvoie la requête en écho

    def add(self, alias, value, metadata=None, models=None, allowed_routes=None):
        self.rows[sha256(value)] = {
            "token": sha256(value),
            "key_alias": alias,
            "metadata": metadata if metadata is not None else {},
            "models": models or [],
            "allowed_routes": allowed_routes or [],
        }

    def by_alias(self, alias):
        return [row for row in self.rows.values() if row["key_alias"] == alias]

    def writes(self):
        return [(m, p) for m, p in self.calls if m == "POST"]


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    @property
    def fake(self):
        return self.server.fake

    def reply(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def bearer(self):
        header = self.headers.get("Authorization", "")
        return header[len("Bearer "):] if header.startswith("Bearer ") else None

    def handle_any(self, method):
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode() if length else ""
        body = json.loads(raw) if raw else {}
        self.fake.calls.append((method, url.path))
        if url.path == "/health/readiness":
            if self.fake.not_ready > 0:
                self.fake.not_ready -= 1
                return self.reply(503, {"status": "unhealthy"})
            return self.reply(200, {"status": "healthy", "db": "connected"})
        if url.path == "/v1/models":
            token = sha256(self.bearer() or "")
            if token not in self.fake.rows or token in self.fake.refuse_on_models:
                return self.reply(401, {"error": {"message": "Authentication Error, Invalid proxy server token"}})
            return self.reply(200, {"object": "list", "data": []})
        if self.bearer() != MASTER:
            return self.reply(401, {"error": {"message": "Authentication Error, Invalid proxy server token"}})
        if (method, url.path) == ("GET", "/key/list"):
            return self.list_keys(query)
        if (method, url.path) == ("POST", "/key/generate"):
            return self.generate(body, raw)
        if (method, url.path) == ("POST", "/key/update"):
            return self.update(body)
        if (method, url.path) == ("POST", "/key/delete"):
            return self.delete(body)
        return self.reply(404, {"error": {"message": "no such route"}})

    do_GET = lambda self: self.handle_any("GET")  # noqa: E731
    do_POST = lambda self: self.handle_any("POST")  # noqa: E731

    def list_keys(self, query):
        page, size = int(query.get("page", 1)), int(query.get("size", 10))
        if size > 100:
            return self.reply(422, {"detail": "size: less than or equal to 100"})
        rows = sorted(self.fake.rows.values(), key=lambda row: row["key_alias"])
        return self.reply(200, {
            "keys": rows[(page - 1) * size:page * size] if query.get("return_full_object") == "true" else [],
            "total_count": len(rows),
            "current_page": page,
            "total_pages": math.ceil(len(rows) / size),
        })

    def generate(self, body, raw):
        key = body.get("key") or ""
        if self.fake.fail_generate:
            return self.reply(400, {"error": {"message": "refused: " + raw}})
        if not key.startswith("sk-") or len(key) < 16:
            return self.reply(400, {"error": {"message": "Invalid key format"}})
        if self.fake.by_alias(body.get("key_alias")):
            return self.reply(400, {"error": {"message": "Key with alias already exists"}})
        if sha256(key) in self.fake.rows:
            return self.reply(400, {"error": {"message": "Unique constraint failed on the token"}})
        self.fake.add(
            body.get("key_alias"), key, metadata=body.get("metadata"), models=body.get("models"),
            allowed_routes=["llm_api_routes"] if body.get("key_type") == "llm_api" else [],
        )
        return self.reply(200, {"key": key, "token": sha256(key)})

    def update(self, body):
        key = body.get("key") or ""
        token = sha256(key) if key.startswith("sk-") else key
        row = self.fake.rows.get(token)
        if row is None:
            return self.reply(404, {"error": {"message": "Key not found."}})
        for field in ("metadata", "models", "allowed_routes"):
            if field in body:
                row[field] = body[field]
        return self.reply(200, {"key": token})

    def delete(self, body):
        deleted = []
        for key in body.get("keys") or []:
            token = sha256(key) if key.startswith("sk-") else key
            if token not in self.fake.rows:
                return self.reply(400, {"error": {"message": "Not all keys passed in were deleted."}})
            del self.fake.rows[token]
            deleted.append(key)
        return self.reply(200, {"deleted_keys": deleted})


class ProvisionKeys(unittest.TestCase):
    def setUp(self):
        self.fake = FakeLiteLLM()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.fake = self.fake
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def run_script(self, apps, master=MASTER, **settings):
        """apps : [(alias, service, models, value)]. Renvoie le processus terminé."""
        self.fake.calls.clear()
        config = {
            "base_url": self.base, "managed_by": MARK, "prune": True, "wait_seconds": 5, "poll_seconds": 0.05,
            "keys": [
                {"alias": alias, "service": service, "models": models, "env": "KEY_%d" % index}
                for index, (alias, service, models, _) in enumerate(apps)
            ],
        }
        config.update(settings)
        environ = dict(os.environ, LITELLM_MASTER_KEY=master)
        environ.update({"KEY_%d" % index: value for index, (_, _, _, value) in enumerate(apps)})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "keys.json")
            with open(path, "w") as handle:
                json.dump(config, handle)
            return subprocess.run(
                [sys.executable, "-I", SCRIPT, path], env=environ, capture_output=True, text=True, timeout=60
            )

    def assistant(self, service="twake-assistant", models=None, value=ASSISTANT):
        return ("assistant", service, models or [], value)

    def assertOk(self, process):
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)

    def assertFailed(self, process, *fragments):
        self.assertEqual(process.returncode, 1, process.stdout)
        for fragment in fragments:
            self.assertIn(fragment, process.stderr)

    # --- une clé qui manque ---------------------------------------------------------------------------------

    def test_registers_a_key_that_is_missing_with_its_service_and_the_mark(self):
        process = self.run_script([self.assistant()])
        self.assertOk(process)
        [row] = self.fake.by_alias("assistant")
        self.assertEqual(row["token"], sha256(ASSISTANT))
        self.assertEqual(row["metadata"], {"service": "twake-assistant", "managed_by": MARK})
        self.assertEqual(row["allowed_routes"], ["llm_api_routes"])
        self.assertIn("created assistant", process.stdout)
        self.assertIn("done: 1 created, 0 updated, 0 rotated, 0 unchanged, 0 deleted", process.stdout)

    def test_gives_the_key_the_models_it_may_call(self):
        self.assertOk(self.run_script([self.assistant(models=["chat", "embed"])]))
        self.assertEqual(self.fake.by_alias("assistant")[0]["models"], ["chat", "embed"])

    def test_registers_one_key_per_app(self):
        self.assertOk(self.run_script([self.assistant(), ("mail", "twake-mail", [], MAIL)]))
        self.assertEqual(self.fake.by_alias("mail")[0]["metadata"]["service"], "twake-mail")
        self.assertEqual(len(self.fake.rows), 2)

    # --- une clé déjà présente -----------------------------------------------------------------------------

    def test_changes_nothing_when_run_again(self):
        self.assertOk(self.run_script([self.assistant()]))
        process = self.run_script([self.assistant()])
        self.assertOk(process)
        self.assertEqual(self.fake.writes(), [])
        self.assertIn("unchanged assistant", process.stdout)

    def test_updates_the_service_and_the_models_of_a_key_without_changing_the_key(self):
        self.assertOk(self.run_script([self.assistant()]))
        before = dict(self.fake.rows)
        self.assertOk(self.run_script([self.assistant(service="twake-assistant-v2", models=["chat"])]))
        [row] = self.fake.by_alias("assistant")
        self.assertEqual(row["token"], sha256(ASSISTANT))
        self.assertEqual(row["metadata"]["service"], "twake-assistant-v2")
        self.assertEqual(row["models"], ["chat"])
        self.assertEqual(self.fake.writes(), [("POST", "/key/update")])
        self.assertEqual(set(before), set(self.fake.rows))

    def test_updates_the_models_of_a_key_when_they_are_all_that_changed(self):
        self.assertOk(self.run_script([self.assistant(models=["chat"])]))
        self.assertOk(self.run_script([self.assistant(models=["chat", "embed"])]))
        self.assertEqual(sorted(self.fake.by_alias("assistant")[0]["models"]), ["chat", "embed"])
        self.assertEqual(self.fake.writes(), [("POST", "/key/update")])

    def test_does_not_mind_the_order_of_the_models(self):
        self.assertOk(self.run_script([self.assistant(models=["chat", "embed"])]))
        self.assertOk(self.run_script([self.assistant(models=["embed", "chat"])]))
        self.assertEqual(self.fake.writes(), [])

    def test_keeps_in_the_metadata_what_it_did_not_put_there(self):
        self.fake.add("assistant", ASSISTANT, metadata={"managed_by": MARK, "service": "old", "tags": ["x"]},
                      allowed_routes=["llm_api_routes"])
        self.assertOk(self.run_script([self.assistant()]))
        self.assertEqual(
            self.fake.by_alias("assistant")[0]["metadata"],
            {"managed_by": MARK, "service": "twake-assistant", "tags": ["x"]},
        )

    def test_restricts_to_the_model_routes_a_key_that_can_do_more(self):
        self.fake.add("assistant", ASSISTANT, metadata={"managed_by": MARK, "service": "twake-assistant"})
        self.assertOk(self.run_script([self.assistant()]))
        self.assertEqual(self.fake.by_alias("assistant")[0]["allowed_routes"], ["llm_api_routes"])

    def test_replaces_a_key_whose_value_changed_removing_the_old_one_first(self):
        self.assertOk(self.run_script([self.assistant()]))
        new_value = "sk-assistant-rotated-0123"
        process = self.run_script([self.assistant(value=new_value)])
        self.assertOk(process)
        [row] = self.fake.by_alias("assistant")
        self.assertEqual(row["token"], sha256(new_value))
        self.assertEqual(self.fake.writes(), [("POST", "/key/delete"), ("POST", "/key/generate")])
        self.assertIn("rotated assistant", process.stdout)

    # --- les clés qui ne sont plus listées ------------------------------------------------------------------

    def test_deletes_the_keys_it_registered_for_an_app_that_is_no_longer_listed(self):
        self.assertOk(self.run_script([self.assistant(), ("mail", "twake-mail", [], MAIL)]))
        process = self.run_script([self.assistant()])
        self.assertOk(process)
        self.assertEqual(self.fake.by_alias("mail"), [])
        self.assertEqual(len(self.fake.by_alias("assistant")), 1)
        self.assertIn("deleted mail", process.stdout)

    def test_never_deletes_a_key_it_did_not_register(self):
        self.fake.add("made-by-hand", "sk-hand-0123456789abcdef", metadata={"service": "other"})
        self.assertOk(self.run_script([self.assistant()]))
        self.assertEqual(len(self.fake.by_alias("made-by-hand")), 1)

    def test_keeps_the_keys_no_longer_listed_when_pruning_is_off(self):
        self.assertOk(self.run_script([self.assistant(), ("mail", "twake-mail", [], MAIL)]))
        self.assertOk(self.run_script([self.assistant()], prune=False))
        self.assertEqual(len(self.fake.by_alias("mail")), 1)

    def test_reads_every_page_of_the_keys_before_deciding(self):
        for index in range(250):
            self.fake.add("a-%03d" % index, "sk-by-hand-%06d-0123456789" % index, metadata={})
        self.fake.add("z-stale", "sk-stale-0123456789abcdef", metadata={"managed_by": MARK, "service": "gone"})
        self.assertOk(self.run_script([self.assistant()]))
        self.assertEqual(self.fake.by_alias("z-stale"), [])
        pages = [path for method, path in self.fake.calls if path == "/key/list"]
        self.assertEqual(len(pages), 3)

    # --- ce qu'il refuse ------------------------------------------------------------------------------------

    def test_refuses_to_take_over_a_key_it_did_not_register_whose_value_is_not_the_one_given(self):
        self.fake.add("assistant", "sk-someone-elses-0123456789", metadata={"service": "other"})
        process = self.run_script([self.assistant()])
        self.assertFailed(process, "assistant", "did not register")
        self.assertEqual(self.fake.writes(), [])
        self.assertEqual(self.fake.by_alias("assistant")[0]["metadata"], {"service": "other"})

    def test_adopts_a_key_it_did_not_register_when_its_value_is_the_one_given(self):
        self.fake.add("assistant", ASSISTANT, metadata={})
        process = self.run_script([self.assistant()])
        self.assertOk(process)
        self.assertEqual(self.fake.by_alias("assistant")[0]["metadata"]["managed_by"], MARK)

    def test_refuses_a_value_that_is_registered_under_another_alias(self):
        self.fake.add("other", ASSISTANT, metadata={"managed_by": MARK})
        process = self.run_script([self.assistant()])
        self.assertFailed(process, "assistant", "'other'")
        self.assertEqual(self.fake.writes(), [])

    def test_changes_nothing_when_one_of_the_apps_is_refused(self):
        self.fake.add("mail", "sk-someone-elses-0123456789", metadata={})
        process = self.run_script([self.assistant(), ("mail", "twake-mail", [], MAIL)])
        self.assertFailed(process, "mail")
        self.assertEqual(self.fake.writes(), [])
        self.assertEqual(self.fake.by_alias("assistant"), [])

    def test_refuses_a_key_value_litellm_would_refuse_before_calling_the_gateway(self):
        for value in ("not-a-key-0123456789abcdef", "sk-short"):
            process = self.run_script([self.assistant(value=value)])
            self.assertFailed(process, "assistant", "sk-")
            self.assertEqual(self.fake.calls, [])

    def test_refuses_an_app_listed_twice(self):
        process = self.run_script([self.assistant(), self.assistant(value=MAIL)])
        self.assertFailed(process, "listed twice")
        self.assertEqual(self.fake.calls, [])

    # --- la passerelle --------------------------------------------------------------------------------------

    def test_waits_for_the_gateway_to_be_ready(self):
        self.fake.not_ready = 3
        self.assertOk(self.run_script([self.assistant()]))
        probes = [path for _, path in self.fake.calls if path == "/health/readiness"]
        self.assertEqual(len(probes), 4)

    def test_gives_up_when_the_gateway_is_never_ready(self):
        self.fake.not_ready = 10 ** 6
        process = self.run_script([self.assistant()], wait_seconds=0.3)
        self.assertFailed(process, "not ready", "HTTP 503")

    def test_reports_a_master_key_the_gateway_refuses(self):
        process = self.run_script([self.assistant()], master="sk-wrong-master-0123456789")
        self.assertFailed(process, "listing the keys", "HTTP 401")
        self.assertNotIn("sk-wrong-master-0123456789", process.stderr + process.stdout)

    def test_fails_when_a_key_does_not_answer_on_the_model_routes(self):
        self.fake.refuse_on_models.add(sha256(ASSISTANT))
        process = self.run_script([self.assistant()])
        self.assertFailed(process, "assistant (HTTP 401)")

    def test_verifies_the_keys_it_left_unchanged_too(self):
        self.assertOk(self.run_script([self.assistant()]))
        self.fake.refuse_on_models.add(sha256(ASSISTANT))
        self.assertFailed(self.run_script([self.assistant()]), "assistant (HTTP 401)")

    # --- secrets --------------------------------------------------------------------------------------------

    def test_never_writes_a_key_value_in_its_output(self):
        process = self.run_script([self.assistant()])
        self.assertOk(process)
        for secret in (MASTER, ASSISTANT):
            self.assertNotIn(secret, process.stdout + process.stderr)

    def test_never_writes_a_key_value_even_when_the_gateway_echoes_the_request(self):
        self.fake.fail_generate = True
        process = self.run_script([self.assistant()])
        self.assertFailed(process, "creating the key of assistant", "HTTP 400")
        for secret in (MASTER, ASSISTANT):
            self.assertNotIn(secret, process.stdout + process.stderr)


if __name__ == "__main__":
    unittest.main()
