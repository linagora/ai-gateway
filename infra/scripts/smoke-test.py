"""Test de bout en bout de LiteLLM par le réseau interne (runbook, phase 5 ; à rejouer après chaque mise à jour).

Crée une équipe et une clé de test limitées à un modèle, vérifie /v1/models (critère 1),
une complétion, la dépense calculée au tarif EUR du modèle, le prix des jetons lus depuis le cache
(même requête longue envoyée deux fois), un message au format Anthropic (/v1/messages, utilisé par
des assistants de code), puis une requête telle que l'envoie Claude Code (en-têtes anthropic-beta, système en
blocs, outils, metadata.user_id, réflexion, context_management) : en flux, avec les événements SSE du message et de
ses blocs de contenu et la dépense enregistrée sur la clé au coût des jetons du flux (les budgets s'appliquent aux
appels de Claude Code), puis sans flux avec un appel d'outil demandé, auquel le modèle doit répondre par un bloc
tool_use, et un appel d'outil par /v1/chat/completions, comme l'envoie OpenCode ; enfin révoque la clé (critère 7 :
401) et supprime l'équipe. Un modèle déclaré sans appel d'outils (appel_outils: false), que le portail écarte des
assistants de code, ne passe pas ces contrôles d'assistants ; un modèle qui leur est proposé et n'appelle pas d'outil
est signalé (ticket #178). N'affiche jamais la clé maître ni la clé de test. Sort en erreur si les jetons lus
depuis le cache ne sont pas comptés à leur prix déclaré, dans le coût calculé comme dans la dépense enregistrée sur
la clé ; sans jeton lu depuis le cache, ce contrôle n'est pas concluant. Sort aussi en erreur si /v1/models ne
donne pas le modèle à la clé de test (critère 1), ou si la clé révoquée n'est pas refusée (critère 7).

La même question est aussi posée en flux (stream), comme le font les assistants de code et les interfaces de conversation :
la dépense enregistrée sur la clé doit suivre le tarif déclaré, comme hors flux. La recette sort en erreur sinon.

Un modèle d'embeddings (type d'API « embeddings ») passe à la place par /v1/embeddings : deux vecteurs de la
taille déclarée, en chaînes au format base64 des SDK OpenAI, puis en nombres sans format ; avec une taille réduite
(dimensions), demandée en base64 comme le font les SDK, des chaînes de cette taille pour un modèle qui l'accepte, un
refus explicite (400) pour les autres ; la dépense enregistrée sur la clé, au prix d'entrée déclaré. La recette sort en
erreur si l'un de ces contrôles échoue.

Une API de décision (type d'API « decision » : JEV, Nox-4B, d3-ultra) reçoit à la place une requête System One : une réponse par
question, sans erreur ; le coût calculé et la dépense enregistrée sur la clé, au tarif déclaré ; un message hors format
refusé explicitement (400). La recette sort en erreur si l'un de ces contrôles échoue.

Un modèle de transcription (type d'API « transcription ») reçoit à la place, par /v1/audio/transcriptions, un extrait parlé
de quelques secondes (voix de synthèse) : texte attendu, dépense enregistrée sur la clé égale à la durée de l'extrait
multipliée par le prix par seconde, prix par minute déclaré au portail cohérent ; puis un M4A, dont la durée est illisible,
que la garde doit refuser (400), le message de l'erreur étant le texte du refus, qui liste les formats acceptés.

Un modèle d'OCR (type d'API « ocr ») reçoit à la place un PDF d'une ligne : texte de la ligne, coût calculé et dépense
enregistrée sur la clé au prix des jetons d'entrée.

Un modèle qui cherche sur le web à chaque requête (prix de recherche déclaré : Perplexity Sonar) reçoit en plus une
question sans profondeur de recherche, puis avec des options sans profondeur (la garde applique celle de la déclaration),
puis à la profondeur « high » : coût calculé et dépense enregistrée sur la clé au prix déclaré, coût facturé par
OpenRouter (converti en euros) à 2 % près ; /v1/messages et /v1/responses, où sa recherche ne serait pas comptée, doivent
être refusés par la garde. Une réponse qui cite des sources du web, pour un modèle sans prix de recherche déclaré, est un
échec : sa recherche ne serait pas comptée.

Un modèle de conversation de Scaleway (sortie_plafonnee) reçoit en plus une demande qui dépasse sa sortie maximale : la
garde doit l'y ramener, Scaleway la refuserait (400).

Exécuté DANS le conteneur litellm (la clé maître y est déjà en variable d'environnement) :
  docker compose exec -T litellm python3 - <model_name> < scripts/smoke-test.py
"""
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://localhost:4000/admin"
MASTER_KEY = os.environ["LITELLM_MASTER_KEY"]
MODEL = sys.argv[1] if len(sys.argv) > 1 else sys.exit("usage : smoke-test.py <model_name>")
# Requête du contrôle du cache : environ 5 000 jetons, au-delà du minimum de mise en cache des fournisseurs.
TEXTE_LONG = "\n".join(
    f"Ligne {i} : la passerelle compte chaque jeton au tarif déclaré, y compris les jetons lus depuis le cache." for i in range(1, 201)
) + "\n\nRéponds uniquement par le mot OK."


def call(method, path, body=None, key=MASTER_KEY, timeout=120, formulaire=None):
    """formulaire : corps multipart/form-data déjà construit (octets, Content-Type), à la place d'un corps JSON."""
    data, type_contenu = formulaire or (json.dumps(body).encode() if body is not None else None, "application/json")
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Authorization": "Bearer " + key, "Content-Type": type_contenu},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = raw[:200].decode(errors="replace")
        return e.code, payload, {k.lower(): v for k, v in e.headers.items()}


def flux(chemin, corps, key, en_tetes=None, timeout=120):
    """Appel en flux (SSE) : lit le corps brut et rend le statut, le content-type, les événements reçus
    (objets des lignes « data: {"type": …} ») et le corps décodé (le début sert à afficher une erreur)."""
    req = urllib.request.Request(
        BASE + chemin,
        data=json.dumps(corps).encode(),
        method="POST",
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json", **(en_tetes or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            statut, type_contenu, brut = r.status, r.headers.get("content-type", ""), r.read()
    except urllib.error.HTTPError as e:
        statut, type_contenu, brut = e.code, e.headers.get("content-type", ""), e.read()
    evenements = []
    for ligne in brut.decode(errors="replace").splitlines():
        if ligne.startswith("data:"):
            try:
                evenement = json.loads(ligne[5:].strip())
            except ValueError:
                continue
            if isinstance(evenement, dict):
                evenements.append(evenement)
    return statut, type_contenu, evenements, brut.decode(errors="replace")


def step(msg):
    print(f"• {msg}", flush=True)


def cout_attendu(usage, prix_cache, profondeur=None):
    """Coût d'une réponse au tarif du modèle ; les jetons lus depuis le cache au prix de lecture déclaré (0 sans prix) ; la
    recherche sur le web au prix déclaré de sa profondeur (par défaut, celle de la déclaration), s'il y en a un."""
    lus = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    recherche = prix_recherche.get(f"search_context_size_{profondeur or profondeur_recherche}", 0)
    return (usage.get("prompt_tokens", 0) - lus) * in_cost + lus * (prix_cache or 0) + usage.get("completion_tokens", 0) * out_cost + recherche


def citations(reponse):
    """Sources du web citées par une réponse de conversation (annotations url_citation) : signe d'une recherche."""
    message = (((reponse or {}).get("choices") or [{}])[0].get("message") or {})
    return [a for a in message.get("annotations") or [] if a.get("type") == "url_citation"]


def message_erreur(reponse):
    """Message de l'erreur d'une réponse (error.message, aux formats d'OpenAI et d'Anthropic), "" sans erreur. Celui d'un
    refus de la garde est le texte du refus, ni dictionnaire, ni « 400: » devant (ticket #247)."""
    erreur = reponse.get("error") if isinstance(reponse, dict) else None
    message = erreur.get("message") if isinstance(erreur, dict) else None
    return message if isinstance(message, str) else ""


def proche(valeur, attendue):
    return abs(valeur - attendue) <= 1e-12 + 1e-6 * abs(attendue)


def depense(token):
    """Dépense enregistrée sur une clé."""
    _, ki, _ = call("GET", f"/key/info?key={token}")
    return ((ki or {}).get("info") or {}).get("spend") or 0


# Deux textes : un vecteur par texte.
TEXTES = ["La passerelle compte chaque jeton au tarif déclaré.", "Un modèle d'embeddings rend un vecteur par texte."]
# Modèles qui acceptent une taille réduite (dimensions) : qwen3-embedding-8b, chez Scaleway, et son double (vérifié le
# 2026-11-21) ; les autres doivent la refuser (400).
TAILLE_REGLABLE = {"qwen3-embedding-8b", "qwen3-embedding-8b-scaleway"}


def vecteurs_recus(reponse):
    """Vecteurs de la réponse, dans son ordre : listes de nombres, ou chaînes en base64."""
    return [d.get("embedding") for d in (reponse or {}).get("data", [])]


def tailles(reponse):
    """Taille de chaque vecteur reçu, en nombres ou en base64 (nombres flottants sur 4 octets, comme les SDK OpenAI)."""
    return [len(base64.b64decode(v)) // 4 if isinstance(v, str) else len(v or []) for v in vecteurs_recus(reponse)]


def formats(reponse):
    """Format de chaque vecteur reçu : « base64 » pour une chaîne, « nombres » pour une liste."""
    return ["base64" if isinstance(v, str) else "nombres" for v in vecteurs_recus(reponse)]


def vectoriser(parametres, test_key):
    """Appel de /v1/embeddings sur les deux textes : statut, réponse, taille de chaque vecteur, jetons d'entrée comptés."""
    st, rep, _ = call("POST", "/v1/embeddings", {"model": MODEL, "input": TEXTES, **parametres}, key=test_key)
    if st != 200:
        return st, rep, [], 0
    return st, rep, tailles(rep), ((rep or {}).get("usage") or {}).get("prompt_tokens") or 0


def attendre_depense(token_id, attendue):
    """Dépense enregistrée sur la clé, relue jusqu'à la valeur attendue : LiteLLM l'écrit en différé."""
    for _ in range(20):
        enregistree = depense(token_id)
        if proche(enregistree, attendue):
            break
        time.sleep(5)
    return enregistree


def controle_cout(libelle, rep, hdr, avant, token_id, echecs):
    """Réponse rendue (HTTP 200) : coût calculé par LiteLLM et dépense enregistrée sur la clé, au tarif déclaré."""
    if in_cost is None or out_cost is None:
        echecs.append(f"{libelle} (tarifs absents)")
        step(f"{libelle} — coût non vérifié : tarifs du modèle absents")
        return
    usage = rep.get("usage") or {}
    attendu = cout_attendu(usage, cache_cost)
    calcule = float(hdr.get("x-litellm-response-cost") or 0)
    enregistree = attendre_depense(token_id, avant + attendu)
    conforme = proche(calcule, attendu) and proche(enregistree, avant + attendu)
    step(f"{libelle} — jetons : {usage.get('prompt_tokens')} entrée + {usage.get('completion_tokens')} sortie ; coût calculé : "
         f"{calcule:.10f}, dépense enregistrée : {enregistree:.10f} ; attendus : {attendu:.10f}, {avant + attendu:.10f} "
         f"→ {'conforme' if conforme else 'échec'}")
    if not conforme:
        echecs.append(f"{libelle} (coût)")


# Requête de Claude Code 2.1.312 (capturée) : en-têtes, puis corps (système en blocs, outil, identifiant de session, réflexion).
# Depuis la 2.1.314 au moins, l'environnement suit la question dans une entrée « system » (ticket #159).
EN_TETES_CLAUDE_CODE = {
    "anthropic-version": "2023-06-01",
    "anthropic-beta": "claude-code-20250219,interleaved-thinking-2025-05-14,context-management-2025-06-27,effort-2025-11-24",
}
# Événements d'une réponse en flux de l'API Messages, dans leur ordre : le contenu de la réponse, texte ou appel d'outil,
# n'arrive que par les événements de ses blocs (content_block_*).
EVENEMENTS_DU_FLUX = ("message_start", "content_block_start", "content_block_delta", "content_block_stop", "message_delta", "message_stop")


def requete_claude_code(question, flux_sse):
    return {
        "model": MODEL,
        "max_tokens": 300,
        "stream": flux_sse,
        "system": [
            {"type": "text", "text": "x-anthropic-billing-header: cc_version=2.1.312; cc_entrypoint=cli;"},
            {"type": "text", "text": "You are Claude Code, Anthropic's official CLI for Claude.", "cache_control": {"type": "ephemeral"}},
        ],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": question}]},
            {"role": "system", "content": [{"type": "text", "text": "# Environment\n - Platform: linux"}]},
        ],
        "tools": [{
            "name": "Read",
            "description": "Reads a file from the local filesystem.",
            "input_schema": {"type": "object", "properties": {"file_path": {"type": "string"}}, "required": ["file_path"]},
        }],
        "metadata": {"user_id": json.dumps({"device_id": "smoke-test", "account_uuid": "", "session_id": "smoke-test"})},
        "thinking": {"type": "adaptive", "display": "omitted"},
        "output_config": {"effort": "high"},
        "context_management": {"edits": [{"type": "clear_thinking_20251015", "keep": "all"}]},
    }


def usage_du_flux(evenements):
    """Usage d'un flux Anthropic (message_start, puis message_delta) converti en clés de chat/completions ; None s'il manque."""
    usage = {}
    for evenement in evenements:
        brut = (evenement.get("message") or {}).get("usage") if evenement.get("type") == "message_start" else evenement.get("usage")
        if isinstance(brut, dict):
            usage.update({k: v for k, v in brut.items() if isinstance(v, int)})
    if "output_tokens" not in usage:
        return None
    lus = usage.get("cache_read_input_tokens", 0)
    return {"prompt_tokens": usage.get("input_tokens", 0) + lus + usage.get("cache_creation_input_tokens", 0),
            "completion_tokens": usage["output_tokens"], "prompt_tokens_details": {"cached_tokens": lus}}


def controle_claude_code(test_key, token_id, echecs):
    """/v1/messages tel que l'envoie Claude Code : en flux (événements SSE, dépense enregistrée), puis sans flux avec un outil."""
    avant = depense(token_id)
    st, type_contenu, evenements, debut = flux(
        "/v1/messages?beta=true", requete_claude_code("Réponds uniquement par le mot OK.", True), test_key, EN_TETES_CLAUDE_CODE)
    types = {e.get("type") for e in evenements}
    manquants = [t for t in EVENEMENTS_DU_FLUX if t not in types]
    conforme = st == 200 and "text/event-stream" in type_contenu and not manquants
    step(f"/v1/messages tel que l'envoie Claude Code, en flux → HTTP {st} ; {type_contenu or 'sans content-type'} ; "
         f"événements : {sorted(t for t in types if t)}" + (f" ; manquants : {manquants}" if manquants else "")
         + f" → {'conforme' if conforme else 'échec'}")
    if not conforme:
        print(debut[:300])
        echecs.append("Claude Code (flux)")
    # Les budgets des clés ne s'appliquent aux appels de Claude Code que si le flux est compté sur la clé : la dépense
    # enregistrée (en différé) doit augmenter du coût des jetons du flux.
    if st != 200:
        step("Claude Code, dépense du flux — non vérifiée : flux refusé")
    elif not in_cost or not out_cost:
        step("Claude Code, dépense du flux — non vérifiée : tarifs du modèle absents")
    else:
        usage = usage_du_flux(evenements)
        attendu = None if usage is None else cout_attendu(usage, cache_cost)
        apres = avant
        for i in range(20):
            apres = depense(token_id)
            if (attendu is None and apres > avant) or (attendu is not None and proche(apres - avant, attendu)):
                break
            if i < 19:
                time.sleep(5)
        conforme = apres > avant if attendu is None else proche(apres - avant, attendu)
        step(f"Claude Code, dépense du flux : {avant:.10f} avant, {apres:.10f} après ; "
             + ("jetons du flux introuvables, hausse seule contrôlée" if attendu is None else f"attendue : {avant + attendu:.10f}")
             + f" → {'conforme' if conforme else 'échec'}")
        if not conforme:
            echecs.append("Claude Code (dépense du flux)")
    # Sans flux, avec un appel d'outil demandé : Claude Code lit les fichiers et agit par les blocs tool_use de la réponse,
    # qui sont donc exigés.
    st, _, _, brut = flux(
        "/v1/messages?beta=true", requete_claude_code("Appelle l'outil Read sur /etc/hostname.", False), test_key, EN_TETES_CLAUDE_CODE)
    try:
        outil = any(b.get("type") == "tool_use" for b in json.loads(brut).get("content", []))
    except (ValueError, AttributeError, TypeError):
        outil = False
    conforme = st == 200 and outil
    step(f"/v1/messages tel que l'envoie Claude Code, sans flux, outil Read demandé → HTTP {st} ; bloc tool_use : "
         f"{'oui' if outil else 'non'} → {'conforme' if conforme else 'échec'}")
    if not conforme:
        print(brut[:300])
        echecs.append("Claude Code (outil)")


# Requête d'OpenCode 2.0.22 (capturée le 2026-11-22) : toujours un message système, dont voici le début, et un outil read
# dont le chemin s'appelle « path ». Sans système, mistral-small-3.2-scaleway répondait en texte (ticket #235).
DEBUT_SYSTEME_OPENCODE = ("You are an AI agent running in OpenCode, a coding agent harness. "
                          "Help the user accomplish their goals using the tools you have available.")


def controle_outil_openai(test_key, echecs):
    """/v1/chat/completions avec un outil, comme l'appelle OpenCode : le modèle doit répondre par un appel d'outil."""
    corps = {
        "model": MODEL,
        "max_tokens": 300,
        "messages": [
            {"role": "system", "content": DEBUT_SYSTEME_OPENCODE},
            {"role": "user", "content": "Appelle l'outil read sur /etc/hostname."},
        ],
        "tools": [{"type": "function", "function": {
            "name": "read",
            "description": "Read the contents of a file or directory.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "File or directory to read"}},
                "required": ["path"],
            },
        }}],
    }
    st, rep, _ = call("POST", "/v1/chat/completions", corps, key=test_key)
    appels = (((rep or {}).get("choices") or [{}])[0].get("message") or {}).get("tool_calls") or []
    conforme = st == 200 and bool(appels)
    step(f"/v1/chat/completions avec un outil, comme OpenCode, outil read demandé → HTTP {st} ; appel d'outil : "
         f"{'oui' if appels else 'non'} → {'conforme' if conforme else 'échec'}")
    if not conforme:
        print(json.dumps(rep, ensure_ascii=False)[:300])
        echecs.append("OpenCode (outil)")


def controle_sortie(test_key, echecs):
    """Une demande qui dépasse d'un jeton la sortie maximale du modèle : la garde l'y ramène, son hébergeur la refuserait."""
    demande = mi["max_output_tokens"] + 1
    corps = {"model": MODEL, "messages": [{"role": "user", "content": "Réponds uniquement par le mot OK."}], "max_tokens": demande}
    st, rep, _ = call("POST", "/v1/chat/completions", corps, key=test_key)
    step(f"sortie — {demande} jetons demandés, un de plus que le maximum du modèle → HTTP {st} → {'conforme' if st == 200 else 'échec'}")
    if st != 200:
        print(json.dumps(rep, ensure_ascii=False)[:300])
        echecs.append("sortie (plafond)")


def controle_embeddings(test_key, token_id, echecs):
    """Vecteurs de la taille déclarée, au format demandé (base64 : des chaînes ; sans format : des nombres) ; taille réduite
    tenue ou refusée ; dépense au prix d'entrée."""
    taille, avant, jetons = mi.get("output_vector_size"), depense(token_id), 0
    for nom, parametres, format_attendu in (("format base64 des SDK", {"encoding_format": "base64"}, "base64"),
                                            ("sans format", {}, "nombres")):
        st, rep, tailles_recues, comptes = vectoriser(parametres, test_key)
        jetons += comptes
        formats_recus = formats(rep) if st == 200 else []
        conforme = (st == 200 and tailles_recues == [taille] * len(TEXTES)
                    and formats_recus == [format_attendu] * len(TEXTES))
        step(f"embeddings, {nom} → HTTP {st} ; tailles des vecteurs : {tailles_recues} ; "
             f"attendues : {[taille] * len(TEXTES)} ; formats : {formats_recus} ; attendu : {format_attendu} → "
             f"{'conforme' if conforme else 'échec'}")
        if st != 200:
            print(json.dumps(rep, ensure_ascii=False)[:500])
        if not conforme:
            echecs.append(f"embeddings ({nom})")
    # Taille réduite, demandée en base64 comme le font les SDK OpenAI : des chaînes de cette taille pour un modèle qui
    # l'accepte, un refus explicite pour les autres ; jamais d'autre taille.
    reglable = MODEL in TAILLE_REGLABLE
    st, rep, tailles_recues, comptes = vectoriser({"dimensions": 256, "encoding_format": "base64"}, test_key)
    jetons += comptes
    formats_recus = formats(rep) if st == 200 else []
    conforme = (st == 200 and tailles_recues == [256] * len(TEXTES) and formats_recus == ["base64"] * len(TEXTES)
                if reglable else st == 400)
    detail = (f"tailles des vecteurs : {tailles_recues} ; formats : {formats_recus}" if st == 200
              else f"refus : {json.dumps(rep, ensure_ascii=False)[:200]}")
    step(f"embeddings, dimensions 256 en base64 ({'à tenir' if reglable else 'à refuser'}) → HTTP {st} ; {detail} → "
         f"{'conforme' if conforme else 'échec'}")
    if not conforme:
        echecs.append("embeddings (dimensions)")
    # LiteLLM 1.102.1 ne renvoie pas le coût d'une réponse d'embeddings dans ses en-têtes : seule la dépense enregistrée
    # sur la clé se contrôle.
    if in_cost is None:
        echecs.append("embeddings (tarif d'entrée absent)")
        step("embeddings — dépense non vérifiée : tarif d'entrée absent")
        return
    attendue = avant + jetons * in_cost
    enregistree = attendre_depense(token_id, attendue)
    conforme = proche(enregistree, attendue)
    step(f"embeddings — dépense enregistrée sur la clé : {enregistree:.10f} ; attendue, {jetons} jetons d'entrée à {in_cost} : {attendue:.10f} → {'conforme' if conforme else 'échec'}")
    if not conforme:
        echecs.append("embeddings (dépense)")


# Requête System One d'une API de décision : une situation et deux questions typées, dans le dernier message.
DECISION = {
    "state": "Le disque du serveur est plein et les écritures échouent depuis ce matin.",
    "questions": {
        "urgent": {"type": "noul", "instructions": "Une action immédiate est-elle requise ?"},
        "composant": {"type": "choice", "instructions": "Quel composant est en cause ?",
                      "criteria": {"reseau": "Réseau", "disque": "Disque et stockage", "application": "Application"}},
    },
}


def controle_decision(test_key, token_id, echecs):
    """Une réponse par question, sans erreur ; coût et dépense au tarif déclaré ; un message hors format refusé (400)."""
    avant = depense(token_id)
    corps = {"model": MODEL, "messages": [{"role": "user", "content": json.dumps(DECISION, ensure_ascii=False)}]}
    st, rep, hdr = call("POST", "/v1/chat/completions", corps, key=test_key)
    try:
        reponses = json.loads(rep["choices"][0]["message"]["content"])["answers"]
    except (TypeError, KeyError, IndexError, ValueError):
        reponses = None
    # Une question refusée (budget de jetons dépassé…) porte un champ error, sous un statut 200.
    conforme = isinstance(reponses, dict) and set(reponses) == set(DECISION["questions"]) and not any(
        isinstance(r, dict) and r.get("error") for r in reponses.values())
    step(f"décision System One → HTTP {st} ; réponses : {json.dumps(reponses if st == 200 else rep, ensure_ascii=False)[:300]} "
         f"→ {'conforme' if conforme else 'échec'}")
    if not conforme:
        echecs.append("décision (réponses)")
    if st == 200:
        controle_cout("décision", rep, hdr, avant, token_id, echecs)
    # Message hors format : un refus explicite, qui rappelle le format attendu.
    st, rep, _ = call("POST", "/v1/chat/completions", {"model": MODEL, "messages": [{"role": "user", "content": "Bonjour"}]}, key=test_key)
    conforme = st == 400 and "System One" in json.dumps(rep, ensure_ascii=False)
    step(f"décision, message hors format → HTTP {st} ; {json.dumps(rep, ensure_ascii=False)[:200]} → {'conforme' if conforme else 'échec'}")
    if not conforme:
        echecs.append("décision (message hors format)")


# Fichiers des recettes, dans le dossier de la passerelle (infra/litellm/recette), seul dossier du serveur monté dans le
# conteneur : la recette, elle, est lue sur l'entrée standard.
FICHIERS_RECETTE = "/app/passerelle/recette"
# Extrait parlé, voix de synthèse sans donnée personnelle : « Bonjour. Ceci est un essai de transcription de la passerelle. »
# (espeak-ng 1.52.0, voix fr, 150 mots par minute), en OGG Opus à 12 kb/s, mono, 16 kHz (ffmpeg). Sa durée, telle que la
# lit soundfile dans l'image de LiteLLM 1.102.1 : 65 386 échantillons à 16 kHz.
DUREE_EXTRAIT = 65386 / 16000
MOTS_EXTRAIT = ("transcription", "passerelle")
# PDF d'une ligne, en image (1 bit, 480 × 96 points) : Scaleway rend blanc un PDF en texte dont la police n'est pas incorporée.
TEXTE_DU_PDF = "Recette de la passerelle LINAGORA"


def fichier_recette(nom):
    with open(f"{FICHIERS_RECETTE}/{nom}", "rb") as f:
        return f.read()


def transcrire(nom, type_contenu, test_key):
    """Appel de /v1/audio/transcriptions avec un fichier de la recette, en multipart/form-data comme les SDK OpenAI."""
    frontiere = uuid.uuid4().hex
    corps = (f'--{frontiere}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{MODEL}\r\n'
             f'--{frontiere}\r\nContent-Disposition: form-data; name="file"; filename="{nom}"\r\n'
             f"Content-Type: {type_contenu}\r\n\r\n").encode() + fichier_recette(nom) + f"\r\n--{frontiere}--\r\n".encode()
    return call("POST", "/v1/audio/transcriptions", key=test_key, formulaire=(corps, f"multipart/form-data; boundary={frontiere}"))


def controle_transcription(test_key, token_id, echecs):
    """Extrait parlé transcrit ; dépense égale à sa durée multipliée par le prix par seconde, prix par minute du portail
    cohérent ; M4A refusé par la garde (400), par le texte du refus, qui liste les formats acceptés."""
    # Prix par seconde : dans litellm_params seulement, /model/info ne le recopie pas dans model_info (1.102.1).
    prix_seconde, prix_minute = lp.get("input_cost_per_second"), mi.get("prix_minute_eur")
    conforme = prix_seconde is not None and prix_minute is not None and proche(prix_minute / 60, prix_seconde)
    step(f"transcription — prix déclarés : {prix_seconde} par seconde (LiteLLM), {prix_minute} par minute (portail) → "
         f"{'conformes' if conforme else 'échec'}")
    if not conforme:
        echecs.append("transcription (prix)")
    avant = depense(token_id)
    st, rep, hdr = transcrire("extrait.ogg", "audio/ogg", test_key)
    texte = rep.get("text") if st == 200 and isinstance(rep, dict) else None
    conforme = isinstance(texte, str) and all(mot in texte.lower() for mot in MOTS_EXTRAIT)
    step(f"transcription d'un extrait de {DUREE_EXTRAIT:.2f} s (OGG Opus) → HTTP {st} ; texte : {texte!r} ; mots attendus : "
         f"{', '.join(MOTS_EXTRAIT)} → {'conforme' if conforme else 'échec'}")
    if st != 200:
        print(json.dumps(rep, ensure_ascii=False)[:500])
    if not conforme:
        echecs.append("transcription (texte)")
    if st == 200 and prix_seconde is not None:
        attendue = avant + DUREE_EXTRAIT * prix_seconde
        enregistree = attendre_depense(token_id, attendue)
        conforme = proche(enregistree, attendue)
        step(f"transcription — coût calculé : {hdr.get('x-litellm-response-cost')} ; dépense enregistrée sur la clé : "
             f"{enregistree:.10f} ; attendue, {DUREE_EXTRAIT} s à {prix_seconde} : {attendue:.10f} → "
             f"{'conforme' if conforme else 'échec'}")
        if not conforme:
            echecs.append("transcription (dépense)")
    # M4A (AAC, une demi-seconde de silence) : durée illisible par soundfile dans l'image de LiteLLM, sur amd64 comme sur
    # arm64 ; LiteLLM compterait la transcription à 0 €. Le MP3, lu sur amd64 seulement, ne convient pas.
    st, rep, _ = transcrire("silence.m4a", "audio/mp4", test_key)
    message = message_erreur(rep)
    conforme = (st == 400 and message.startswith("Fichier audio refusé par la passerelle LINAGORA")
                and all(extrait in message for extrait in ("Formats acceptés", "Accepted formats", "WAV", "FLAC", "OGG")))
    step(f"transcription d'un M4A (durée illisible) → HTTP {st} ; {json.dumps(rep, ensure_ascii=False)[:300]} → "
         f"{'conforme' if conforme else 'échec'}")
    if not conforme:
        echecs.append("transcription (format illisible)")


def controle_ocr(test_key, token_id, echecs):
    """PDF d'une ligne, seul dans le message et sans consigne : texte de la ligne ; coût calculé et dépense enregistrée sur
    la clé au prix des jetons d'entrée."""
    avant = depense(token_id)
    pdf = base64.b64encode(fichier_recette("ligne.pdf")).decode()
    corps = {"model": MODEL, "messages": [{"role": "user", "content": [
        {"type": "file", "file": {"file_data": f"data:application/pdf;base64,{pdf}"}}]}]}
    st, rep, hdr = call("POST", "/v1/chat/completions", corps, key=test_key)
    texte = ((rep.get("choices") or [{}])[0].get("message") or {}).get("content") if st == 200 and isinstance(rep, dict) else None
    # Texte rendu en Markdown (« 1. **Recette … ** ») : comparé sans ses marques, ni ses retours à la ligne.
    sans_marques = " ".join(re.sub(r"[*_`#]", "", texte or "").split()).lower()
    conforme = TEXTE_DU_PDF.lower() in sans_marques
    step(f"OCR d'un PDF d'une ligne → HTTP {st} ; texte : {texte!r} ; attendu : {TEXTE_DU_PDF!r} → "
         f"{'conforme' if conforme else 'échec'}")
    if st != 200:
        print(json.dumps(rep, ensure_ascii=False)[:500])
    if not conforme:
        echecs.append("OCR (texte)")
    if st == 200:
        controle_cout("OCR", rep, hdr, avant, token_id, echecs)


def controle_flux(test_key, token_id, echecs):
    """Question posée en flux : dépense enregistrée sur la clé au tarif déclaré, comme hors flux (LiteLLM 1.102.1 y reprenait
    le coût renvoyé par OpenRouter, en dollars, au lieu des prix déclarés ; corrigé par la garde)."""
    avant = depense(token_id)
    corps = {"model": MODEL, "messages": [{"role": "user", "content": "Réponds uniquement par le mot OK."}], "max_tokens": 300,
             "stream": True, "stream_options": {"include_usage": True}}
    st, _, morceaux, brut = flux("/v1/chat/completions", corps, test_key)
    if st != 200:
        echecs.append("flux (requête refusée)")
        step(f"flux → HTTP {st} ; {brut[:300]}")
        return
    usage = next((m["usage"] for m in reversed(morceaux) if m.get("usage")), None)
    if not usage:
        echecs.append("flux (usage absent)")
        step(f"flux → {len(morceaux)} morceaux, aucun ne donne l'usage → échec")
        return
    attendu = cout_attendu(usage, cache_cost)
    enregistree = attendre_depense(token_id, avant + attendu) - avant
    conforme = proche(enregistree, attendu)
    step(f"flux → {len(morceaux)} morceaux ; jetons : {usage.get('prompt_tokens')} entrée + {usage.get('completion_tokens')} sortie ; "
         f"dépense enregistrée : {enregistree:.10f} ; attendue au tarif du modèle : {attendu:.10f} → {'conforme' if conforme else 'échec'}")
    if not conforme:
        echecs.append("flux (dépense)")


def controle_recherche(test_key, token_id, echecs):
    """Recherche sans profondeur demandée, avec des options sans profondeur (la profondeur de la déclaration, appliquée par
    la garde), puis « high » : coût calculé et dépense enregistrée au prix déclaré ; coût facturé par OpenRouter, converti
    comme les prix déclarés, à 2 % près (il dit si la profondeur a été transmise)."""
    question = [{"role": "user", "content": "Quelle est la capitale de la Slovénie ? Réponds en une phrase."}]
    for libelle, profondeur, extra in (("sans profondeur", profondeur_recherche, {}),
                                       ("options sans profondeur", profondeur_recherche, {"web_search_options": {}}),
                                       ("high", "high", {"web_search_options": {"search_context_size": "high"}})):
        avant = depense(token_id)
        st, rep, hdr = call("POST", "/v1/chat/completions", {"model": MODEL, "messages": question, "max_tokens": 100, **extra}, key=test_key)
        if st != 200:
            echecs.append(f"recherche {libelle} (requête refusée)")
            step(f"recherche {libelle} → HTTP {st} ; {json.dumps(rep, ensure_ascii=False)[:300]}")
            continue
        usage = rep.get("usage") or {}
        attendu = cout_attendu(usage, cache_cost, profondeur)
        calcule = float(hdr.get("x-litellm-response-cost") or 0)
        enregistree = attendre_depense(token_id, avant + attendu) - avant
        # Coût en dollars qu'OpenRouter renvoie dans l'usage de la réponse : absent, il n'est pas comparé.
        facture = None if usage.get("cost") is None else usage["cost"] * (1 + (mi.get("frais_openrouter") or 0)) * (mi.get("fx_rate_usd_eur") or 0)
        conforme = proche(calcule, attendu) and proche(enregistree, attendu) and (facture is None or abs(facture - attendu) <= 0.02 * attendu)
        step(f"recherche {libelle} ({profondeur}) → {len(citations(rep))} sources citées ; coût calculé : {calcule:.10f}, dépense enregistrée : "
             f"{enregistree:.10f} ; attendus : {attendu:.10f} ; facturé par OpenRouter : {'non renvoyé' if facture is None else f'{facture:.10f}'} "
             f"→ {'conforme' if conforme else 'échec'}")
        if not conforme:
            echecs.append(f"recherche {libelle} (coût)")


st, info, _ = call("GET", "/model/info")
deployments = [m for m in (info or {}).get("data", []) if m.get("model_name") == MODEL]
if not deployments:
    sys.exit(f"modèle {MODEL} introuvable dans /model/info (HTTP {st})")
mi = deployments[0].get("model_info") or {}
in_cost, out_cost = mi.get("input_cost_per_token"), mi.get("output_cost_per_token")
cache_cost = mi.get("cache_read_input_token_cost")
# Recherche sur le web facturée à chaque requête : prix par profondeur ; profondeur par défaut de la déclaration, que la
# garde applique aux requêtes qui n'en demandent pas (la profondeur moyenne, sans déclaration).
lp = deployments[0].get("litellm_params") or {}
prix_recherche = lp.get("search_context_cost_per_query") or {}
profondeur_recherche = (lp.get("web_search_options") or {}).get("search_context_size", "medium")
step(f"modèle {MODEL} : niveau {mi.get('data_level')}, devise {mi.get('pricing_currency')}, tarifs {in_cost} / {out_cost} par jeton")

st, team, _ = call("POST", "/team/new", {"team_alias": "test-install", "models": [MODEL]})
team_id = (team or {}).get("team_id")
step(f"POST /team/new → HTTP {st}")
if not team_id:
    sys.exit(json.dumps(team, ensure_ascii=False)[:500])

token_id = test_key = None
echecs = []
try:
    st, gen, _ = call(
        "POST",
        "/key/generate",
        {
            "team_id": team_id,
            "models": [MODEL],
            "key_alias": "test-install-e2e",
            "duration": "1h",
            "max_budget": 1,
            "metadata": {"project": "test-install", "data_level": mi.get("data_level"), "key_type": "SERVICE"},
        },
    )
    test_key = (gen or {}).get("key")
    token_id = (gen or {}).get("token_id") or (gen or {}).get("token")
    step(f"POST /key/generate → HTTP {st} ; clé reçue : {'oui' if test_key else 'non'} ; empreinte : {'oui' if token_id else 'non'}")
    if not test_key:
        sys.exit(json.dumps(gen, ensure_ascii=False)[:500])

    st, models, _ = call("GET", "/v1/models", key=test_key)
    ids = [m["id"] for m in (models or {}).get("data", [])]
    step(f"critère 1 — /v1/models avec la clé de test → HTTP {st}, modèles : {ids}")
    if st != 200 or MODEL not in ids:
        echecs.append("critère 1 (/v1/models)")

    if mi.get("type_api") == "embeddings":
        controle_embeddings(test_key, token_id, echecs)
    elif mi.get("type_api") == "decision":
        controle_decision(test_key, token_id, echecs)
    elif mi.get("type_api") == "transcription":
        controle_transcription(test_key, token_id, echecs)
    elif mi.get("type_api") == "ocr":
        controle_ocr(test_key, token_id, echecs)
    else:
        t0 = time.time()
        st, comp, hdr = call(
            "POST",
            "/v1/chat/completions",
            {"model": MODEL, "messages": [{"role": "user", "content": "Réponds uniquement par le mot OK."}], "max_tokens": 300},
            key=test_key,
        )
        usage = (comp or {}).get("usage") or {}
        content = (((comp or {}).get("choices") or [{}])[0].get("message") or {}).get("content")
        step(f"chat/completions → HTTP {st} en {time.time() - t0:.1f} s ; réponse : {str(content)[:60]!r} ; jetons : {usage.get('prompt_tokens')} entrée + {usage.get('completion_tokens')} sortie")
        if st != 200:
            print(json.dumps(comp, ensure_ascii=False)[:500])
        elif in_cost is not None and out_cost is not None:
            step(f"coût calculé par LiteLLM : {hdr.get('x-litellm-response-cost')} ; attendu au tarif du modèle : {cout_attendu(usage, cache_cost):.10f}")

            for i in range(20):
                spend = depense(token_id)
                if spend > 0:
                    step(f"/key/info → dépense enregistrée sur la clé : {spend:.10f} (après ~{i * 5} s)")
                    break
                time.sleep(5)
            else:
                step("/key/info → dépense toujours nulle après 100 s")
        if st == 200 and citations(comp) and not prix_recherche:
            echecs.append("recherche (prix non déclaré)")
            step("recherche — échec : la réponse cite des sources du web, sans prix de recherche déclaré (recherche_usd)")
        if in_cost is None or out_cost is None:
            step("flux — non vérifié : tarifs du modèle absents")
        else:
            controle_flux(test_key, token_id, echecs)
        if prix_recherche:
            controle_recherche(test_key, token_id, echecs)

        # Jetons lus depuis le cache : la même requête longue deux fois, la seconde lisant en général son début dans le cache
        # implicite du fournisseur. LiteLLM doit les compter au prix de lecture déclaré ; sans ce prix, la 1.102.1 les
        # compte à 0 €. Sans jeton lu depuis le cache, le contrôle n'est pas concluant (ce n'est pas un échec).
        longue = {"model": MODEL, "messages": [{"role": "user", "content": TEXTE_LONG}], "max_tokens": 300}
        avant = depense(token_id)
        couts = []
        for passage in range(2):
            if passage:
                time.sleep(5)
            st, comp, hdr = call("POST", "/v1/chat/completions", longue, key=test_key)
            if st != 200:
                break
            couts.append(float(hdr.get("x-litellm-response-cost") or 0))
        # Leur dépense s'écrit en différé, par l'un ou l'autre worker : l'attendre, même quand le contrôle n'est pas concluant,
        # sinon elle peut arriver pendant un contrôle suivant, après sa dépense « avant » (ticket #235).
        enregistree = attendre_depense(token_id, avant + sum(couts))
        usage = (comp or {}).get("usage") or {}
        lus = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        step(f"cache — requête longue rejouée → HTTP {st} ; jetons : {usage.get('prompt_tokens')} entrée, dont {lus} lus depuis le cache, + {usage.get('completion_tokens')} sortie")
        if st != 200:
            echecs.append("cache (requête refusée)")
            print(json.dumps(comp, ensure_ascii=False)[:500])
        elif in_cost is None or out_cost is None:
            step("cache — non vérifié : tarifs du modèle absents")
        elif not lus:
            step("cache — non concluant : aucun jeton lu depuis le cache (le fournisseur n'a pas mis la requête en cache)")
        elif cache_cost is None:
            echecs.append("cache (prix de lecture non déclaré)")
            step("cache — échec : prix de lecture du cache non déclaré, LiteLLM compte ces jetons à 0 €")
        else:
            attendu = cout_attendu(usage, cache_cost)
            calcule = proche(couts[1], attendu)
            step(f"cache — coût calculé par LiteLLM : {couts[1]:.10f} ; attendu, jetons lus au prix de lecture du cache ({cache_cost} par jeton) : {attendu:.10f} → {'conforme' if calcule else 'échec'}")
            # La dépense enregistrée sur la clé, attendue plus haut, doit compter ces jetons au même prix.
            total = avant + couts[0] + attendu
            enregistre = proche(enregistree, total)
            step(f"cache — dépense enregistrée sur la clé : {enregistree:.10f} ; attendue : {total:.10f} → {'conforme' if enregistre else 'échec'}")
            if not (calcule and enregistre):
                echecs.append("cache (coût)")

        # Format Anthropic, utilisé par des assistants de code : LiteLLM le traduit selon la route du modèle (2026-09-26 :
        # la route openai/… de Qwen3.8 passait par l'API Responses, refusée par OVH, alors que chat/completions répondait).
        message = {"model": MODEL, "messages": [{"role": "user", "content": "Réponds uniquement par le mot OK."}], "max_tokens": 300}
        if prix_recherche:
            # Modèle qui cherche sur le web : par /v1/messages et /v1/responses, LiteLLM ne compte pas sa recherche ; la garde
            # refuse ces API pour lui, avant tout appel payant.
            for chemin, corps in (("/v1/messages", message), ("/v1/responses", {"model": MODEL, "input": "Réponds uniquement par le mot OK."})):
                st, rep, _ = call("POST", chemin, corps, key=test_key)
                refuse = st == 400 and message_erreur(rep).startswith("API refusée par la passerelle LINAGORA")
                step(f"{chemin} → HTTP {st} ; {'refusé par la garde' if refuse else json.dumps(rep, ensure_ascii=False)[:300]} → {'conforme' if refuse else 'échec'}")
                if not refuse:
                    echecs.append(f"recherche ({chemin} {'refusé hors format' if st == 400 else 'accepté'})")
        else:
            avant_message = depense(token_id)
            st, msg, hdr = call("POST", "/v1/messages", message, key=test_key)
            texte = [b.get("text") for b in (msg or {}).get("content", []) if b.get("type") == "text"] if st == 200 else None
            step(f"/v1/messages (format Anthropic) → HTTP {st} ; " + (f"réponse : {str(texte)[:60]}" if st == 200 else f"erreur : {json.dumps(msg, ensure_ascii=False)[:300]}"))
            if st == 200 and in_cost and out_cost:
                # La dépense de cet appel s'écrit en différé : l'attendre, pour ne pas la prendre pour celle du flux.
                attendre_depense(token_id, avant_message + float(hdr.get("x-litellm-response-cost") or 0))
            # Assistants de code : ils envoient des outils à chaque requête. Le portail ne leur propose pas un modèle déclaré
            # sans appel d'outils ; un modèle qu'il leur propose doit en appeler un, au format de chacun.
            if mi.get("appel_outils") is False:
                step("assistants de code — modèle déclaré sans appel d'outils (appel_outils), écarté par le portail : "
                     "contrôles de Claude Code et d'OpenCode non faits")
            else:
                controle_claude_code(test_key, token_id, echecs)
                controle_outil_openai(test_key, echecs)
                if {"Claude Code (outil)", "OpenCode (outil)"} & set(echecs):
                    step("assistants de code — échec : le portail leur propose ce modèle, qui n'appelle pas d'outil ; le déclarer "
                         "sans appel d'outils (appel_outils: false) ou corriger sa route")
        if mi.get("sortie_plafonnee"):
            controle_sortie(test_key, echecs)
finally:
    if token_id:
        st, _, _ = call("POST", "/key/delete", {"keys": [token_id]})
        step(f"POST /key/delete → HTTP {st}")
    if test_key:
        for i in range(6):
            st, _, _ = call("GET", "/v1/models", key=test_key)
            if st == 401:
                break
            time.sleep(5)
        step(f"critère 7 — /v1/models avec la clé révoquée → HTTP {st}")
        if st != 401:
            echecs.append("critère 7 (clé révoquée encore acceptée)")
    st, _, _ = call("POST", "/team/delete", {"team_ids": [team_id]})
    step(f"POST /team/delete → HTTP {st}")

if echecs:
    sys.exit(f"échec : {', '.join(echecs)}")
