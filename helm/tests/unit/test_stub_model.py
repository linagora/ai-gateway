"""Le modèle factice de la recette kind (helm/tests/kind/stub-model.py), lancé comme la recette le lance.

La passerelle prend l'identifiant de la réponse de l'amont pour clé de la ligne qu'elle écrit dans son journal
(litellm/proxy/spend_tracking/spend_tracking_utils.py, get_spend_logs_id), et n'écrit pas deux fois la même ligne
(litellm/proxy/utils.py, create_many avec skip_duplicates=True). Un modèle factice qui répond toujours avec le même
identifiant fait donc perdre au journal tous les appels après le premier, et la recette ne verrait plus ses appels.

    python3 -I -m unittest discover -s helm/tests/unit
"""

import contextlib
import http.server
import importlib.util
import io
import json
import os
import threading
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
STUB = os.path.join(HERE, "..", "kind", "stub-model.py")


def load_stub():
    spec = importlib.util.spec_from_file_location("stub_model", STUB)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StubModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Le modèle factice écrit chaque requête qu'il reçoit sur la sortie standard : ici, personne ne la lit.
        cls.silence = contextlib.redirect_stdout(io.StringIO())
        cls.silence.__enter__()
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), load_stub().Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = "http://127.0.0.1:%d/v1/chat/completions" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.silence.__exit__(None, None, None)

    def post(self, **fields):
        body = {"model": "stub-chat", "messages": [{"role": "user", "content": "hello"}], **fields}
        request = urllib.request.Request(
            self.url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.read().decode()

    def test_each_answer_has_its_own_identifier(self):
        first = json.loads(self.post())["id"]
        second = json.loads(self.post())["id"]
        self.assertNotEqual(first, second)

    def test_a_stream_has_one_identifier_for_all_its_chunks_and_not_the_one_of_another_answer(self):
        chunks = [
            json.loads(line[len("data: "):])
            for line in self.post(stream=True).splitlines()
            if line.startswith("data: ") and line != "data: [DONE]"
        ]
        ids = {chunk["id"] for chunk in chunks}
        self.assertGreater(len(chunks), 1)
        self.assertEqual(len(ids), 1)
        self.assertNotIn(json.loads(self.post())["id"], ids)


if __name__ == "__main__":
    unittest.main()
