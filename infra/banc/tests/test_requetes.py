"""Chaque sorte de requête qu'une application envoie à la passerelle traverse LiteLLM jusqu'au faux modèle, et sa réponse revient."""
import base64
import hashlib
import struct

from support.audio import recette
from support.banc import CLE_DU_FOURNISSEUR, CONVERSATION, EMBEDDINGS, CasBanc


class TestRequetes(CasBanc):
    def test_une_conversation_rend_la_reponse_du_modele(self):
        self.modele.programmer_conversation(texte="Bonjour, ici le faux modèle.", jetons_entree=12, jetons_sortie=4)

        reponse = self.conversation()

        self.assertEqual(reponse.statut, 200, reponse.texte)
        corps = reponse.json()
        self.assertEqual(corps["choices"][0]["message"]["content"], "Bonjour, ici le faux modèle.")
        self.assertEqual((corps["usage"]["prompt_tokens"], corps["usage"]["completion_tokens"]), (12, 4))

    def test_la_passerelle_appelle_le_modele_avec_sa_propre_cle(self):
        self.conversation()

        [appel] = self.modele.appels
        self.assertEqual(appel.chemin, "/v1/chat/completions")
        self.assertEqual(appel.corps["messages"], [{"role": "user", "content": "Bonjour ?"}])
        self.assertEqual(appel.en_tetes["authorization"], f"Bearer {CLE_DU_FOURNISSEUR}")

    def test_une_conversation_en_flux_rend_les_morceaux_du_modele_puis_la_fin_du_flux(self):
        self.modele.programmer_conversation(texte="Un deux trois", jetons_entree=9, jetons_sortie=3)

        reponse = self.conversation(stream=True, stream_options={"include_usage": True})

        self.assertEqual(reponse.statut, 200, reponse.texte)
        self.assertTrue(reponse.en_tetes["content-type"].startswith("text/event-stream"), reponse.en_tetes)
        evenements = reponse.evenements()
        self.assertEqual(evenements[-1], "[DONE]")
        contenus = [e["choices"][0]["delta"].get("content") or "" for e in evenements[:-1] if e["choices"]]
        self.assertEqual("".join(contenus), "Un deux trois")
        usage = next(e["usage"] for e in evenements[:-1] if e.get("usage"))
        self.assertEqual((usage["prompt_tokens"], usage["completion_tokens"]), (9, 3))

    def test_une_cle_au_budget_epuise_est_refusee_en_429_sans_appeler_le_modele(self):
        cle = self.banc.creer_cle("sk-banc-budget-epuise", "banc-budget", max_budget=1, spend=2)

        reponse = self.passerelle.appeler("POST", "/v1/chat/completions", {
            "model": CONVERSATION, "messages": [{"role": "user", "content": "Bonjour ?"}]}, cle=cle)

        self.assertEqual(reponse.statut, 429, reponse.texte)
        self.assertEqual(reponse.json()["error"]["type"], "budget_exceeded")
        self.assertEqual(self.modele.appels, [], "la requête refusée est partie au modèle")

    def test_des_embeddings_rendent_les_vecteurs_du_modele(self):
        self.modele.programmer_embeddings(vecteurs=[[0.5, -0.25, 2.0], [1.0, 0.0, -1.5]], jetons_entree=6)

        reponse = self.passerelle.appeler("POST", "/v1/embeddings", {"model": EMBEDDINGS, "input": ["un", "deux"]})

        self.assertEqual(reponse.statut, 200, reponse.texte)
        corps = reponse.json()
        self.assertEqual([d["embedding"] for d in corps["data"]], [[0.5, -0.25, 2.0], [1.0, 0.0, -1.5]])
        self.assertEqual(corps["usage"]["prompt_tokens"], 6)

    def test_des_embeddings_demandes_en_base64_comme_le_font_les_sdk_openai_rendent_les_memes_vecteurs(self):
        self.modele.programmer_embeddings(vecteurs=[[0.5, -0.25, 2.0]])

        reponse = self.passerelle.appeler(
            "POST", "/v1/embeddings", {"model": EMBEDDINGS, "input": "un", "encoding_format": "base64"})

        self.assertEqual(reponse.statut, 200, reponse.texte)
        vecteur = reponse.json()["data"][0]["embedding"]
        self.assertEqual(struct.unpack("<3f", base64.b64decode(vecteur)), (0.5, -0.25, 2.0))

    def test_une_transcription_rend_le_texte_du_modele_et_lui_envoie_le_fichier_tel_quel(self):
        self.modele.programmer_transcription(texte="Bonjour, ceci est un essai.", duree=4.1)
        octets = recette("extrait.ogg")

        reponse = self.transcrire("extrait.ogg", "audio/ogg", octets)

        self.assertEqual(reponse.statut, 200, reponse.texte)
        self.assertEqual(reponse.json()["text"], "Bonjour, ceci est un essai.")
        [appel] = self.modele.appels
        self.assertEqual(appel.chemin, "/v1/audio/transcriptions")
        self.assertEqual(hashlib.sha256(appel.fichier.octets).hexdigest(), hashlib.sha256(octets).hexdigest())
