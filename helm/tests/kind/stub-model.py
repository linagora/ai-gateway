#!/usr/bin/env python3
"""Un minuscule modèle compatible avec OpenAI, l'amont de la passerelle dans la recette kind du chart. Bibliothèque
standard seulement.

    POST /v1/chat/completions   une chat completion, ou un flux de chunks quand "stream" vaut true
    GET  /v1/models             les modèles qu'il expose
    GET  /__requests            ce que le modèle factice a reçu, le plus récent en dernier :
                                {"requests": [{method, path, headers, body}]}
                                (?clear=1 vide la liste après l'avoir lue)

Le modèle factice exige la clé qu'on lui donne dans UPSTREAM_API_KEY, comme le fait un compte de fournisseur. Un
message qui contient le mot "slow" reçoit sa réponse au bout de deux secondes, pour qu'un appel soit encore en cours
quand la recette tue un réplica. Il écoute sur PORT (8080 par défaut).
Chaque requête est aussi écrite sur la sortie standard, un objet JSON par ligne.
Chaque réponse a son propre identifiant : la passerelle en fait la clé de la ligne de son journal, et n'écrit pas deux
fois la même (voir helm/tests/unit/test_stub_model.py).
"""

import collections
import http.server
import json
import os
import threading
import time
import urllib.parse
import uuid

KEY = os.environ.get("UPSTREAM_API_KEY", "")
SLOW_SECONDS = 2
RECEIVED = collections.deque(maxlen=500)
LOCK = threading.Lock()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send_json(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode() if length else ""
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            return {"unparsable": raw}

    def record(self, body):
        entry = {
            "method": self.command,
            "path": self.path,
            "headers": {name.lower(): value for name, value in self.headers.items()},
            "body": body,
        }
        with LOCK:
            RECEIVED.append(entry)
        # La clé du compte reste dans /__requests, pour que la recette la contrôle, et hors des logs, que la CI garde.
        headers = {name: "***" if name == "authorization" else value for name, value in entry["headers"].items()}
        print(json.dumps({"stub_received": dict(entry, headers=headers)}), flush=True)

    def authorized(self):
        return not KEY or self.headers.get("Authorization") == "Bearer " + KEY

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/__requests":
            with LOCK:
                answer = {"requests": list(RECEIVED)}
                if urllib.parse.parse_qs(url.query).get("clear") == ["1"]:
                    RECEIVED.clear()
            return self.send_json(200, answer)
        self.record({})
        if not self.authorized():
            return self.send_json(401, {"error": {"message": "bad key", "type": "invalid_request_error"}})
        if url.path == "/v1/models":
            return self.send_json(200, {"object": "list", "data": [{"id": "stub-model", "object": "model"}]})
        return self.send_json(404, {"error": {"message": "no such route"}})

    def do_POST(self):
        body = self.read_body()
        self.record(body)
        if not self.authorized():
            return self.send_json(401, {"error": {"message": "bad key", "type": "invalid_request_error"}})
        if urllib.parse.urlsplit(self.path).path != "/v1/chat/completions":
            return self.send_json(404, {"error": {"message": "no such route"}})
        if "slow" in json.dumps(body.get("messages", [])):
            time.sleep(SLOW_SECONDS)
        model = body.get("model", "stub-model")
        words = ["Hello", "from", "the", "stub"]
        usage = {"prompt_tokens": 5, "completion_tokens": len(words), "total_tokens": 5 + len(words)}
        created = int(time.time())
        completion_id = "chatcmpl-stub-" + uuid.uuid4().hex
        if not body.get("stream"):
            return self.send_json(200, {
                "id": completion_id, "object": "chat.completion", "created": created, "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": " ".join(words)},
                             "finish_reason": "stop"}],
                "usage": usage,
            })
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def chunk(delta, finish=None, with_usage=False):
            data = {"id": completion_id, "object": "chat.completion.chunk", "created": created, "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}] if not with_usage else []}
            if with_usage:
                data["usage"] = usage
            self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
            self.wfile.flush()

        chunk({"role": "assistant", "content": ""})
        for word in words:
            chunk({"content": word + " "})
        chunk({}, finish="stop")
        if (body.get("stream_options") or {}).get("include_usage"):
            chunk({}, with_usage=True)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    server = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print("stub model on :%d" % port, flush=True)
    server.serve_forever()
