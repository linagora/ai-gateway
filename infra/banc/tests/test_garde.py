"""La garde (infra/litellm/garde.py) : ses refus (la requête ne part pas au faux modèle, et l'appelant lit le texte du refus) et
ce qu'elle retire d'une requête qu'elle laisse passer."""
from support.audio import recette, wav
from support.banc import CONVERSATION, EMBEDDINGS, CasBanc

# Les paramètres de PARAMETRES_INTERDITS dans garde.py, recopiés ici avec une valeur qui changerait de modèle ou de
# fournisseur : la liste du test est indépendante de celle de la garde, pour qu'un paramètre retiré de la garde fasse
# échouer un test. Un paramètre qu'on ajoute à la garde demande sa ligne ici. Les replis nomment un modèle que la clé de
# test peut appeler : pour un autre, LiteLLM refuse la requête (403, « key not allowed to access model ») avant la garde.
PARAMETRES_INTERDITS = {
    "models": ["autre-modele"],
    "route": "fallback",
    "provider": {"only": ["autre-fournisseur"]},
    "plugins": [{"id": "web"}],
    "preset": "autre-reglage",
    "usage": {"include": True},
    "extra_body": {"provider": {"only": ["autre-fournisseur"]}},
    "additional_drop_params": ["temperature"],
    "fallbacks": [EMBEDDINGS],
    "context_window_fallbacks": [{CONVERSATION: [EMBEDDINGS]}],
    "content_policy_fallbacks": [{CONVERSATION: [EMBEDDINGS]}],
}


def refus_de_parametre(*noms):
    return (f"Paramètre refusé par la passerelle LINAGORA : {', '.join(noms)}. "
            "Le modèle et le fournisseur sont fixés par la passerelle.")


class TestGardeParametres(CasBanc):
    def assertRefuse(self, reponse, message):
        self.assertEqual(reponse.statut, 400, reponse.texte)
        self.assertEqual(reponse.json()["error"]["type"], "invalid_request_error")
        self.assertEqual(reponse.message_erreur(), message)
        self.assertEqual(self.modele.appels, [], "la requête refusée est partie au modèle")

    def test_un_parametre_qui_changerait_de_modele_ou_de_fournisseur_est_refuse(self):
        for nom, valeur in PARAMETRES_INTERDITS.items():
            with self.subTest(nom):
                self.modele.reinitialiser()

                reponse = self.conversation(**{nom: valeur})

                self.assertRefuse(reponse, refus_de_parametre(nom))

    def test_le_refus_nomme_tous_les_parametres_interdits_de_la_requete(self):
        reponse = self.conversation(route="fallback", extra_body={}, models=["autre-modele"])

        self.assertRefuse(reponse, refus_de_parametre("extra_body", "models", "route"))

    def test_les_embeddings_refusent_aussi_ces_parametres(self):
        reponse = self.passerelle.appeler("POST", "/v1/embeddings", {
            "model": EMBEDDINGS, "input": "un", "extra_body": {"provider": {"only": ["autre-fournisseur"]}}})

        self.assertRefuse(reponse, refus_de_parametre("extra_body"))

    def test_les_transcriptions_refusent_aussi_ces_parametres(self):
        reponse = self.transcrire("extrait.ogg", "audio/ogg", recette("extrait.ogg"), preset="autre-reglage")

        self.assertRefuse(reponse, refus_de_parametre("preset"))


class TestGardeParametresRetires(CasBanc):
    """Un paramètre que la garde retire sans refuser la requête : la requête passe, et le modèle ne le reçoit pas."""

    PERSONNE = "email:alice@example.org"

    def test_safety_identifier_n_atteint_pas_le_modele_par_la_conversation(self):
        reponse = self.conversation(safety_identifier=self.PERSONNE)

        self.assertEqual(reponse.statut, 200, reponse.texte)
        [appel] = self.modele.appels
        self.assertEqual(appel.chemin, "/v1/chat/completions")
        self.assertNotIn("safety_identifier", appel.corps)
        self.assertEqual(appel.corps["messages"][-1]["content"], "Bonjour ?", "le reste de la requête est passé")

    def test_safety_identifier_n_atteint_pas_le_modele_par_les_embeddings(self):
        reponse = self.passerelle.appeler("POST", "/v1/embeddings", {
            "model": EMBEDDINGS, "input": "un", "safety_identifier": self.PERSONNE})

        self.assertEqual(reponse.statut, 200, reponse.texte)
        [appel] = self.modele.appels
        self.assertEqual(appel.chemin, "/v1/embeddings")
        self.assertNotIn("safety_identifier", appel.corps)
        self.assertEqual(reponse.json()["data"][0]["index"], 0, "les embeddings reviennent")


class TestGardeAudio(CasBanc):
    def test_un_fichier_dont_la_duree_est_illisible_est_refuse_avant_le_modele(self):
        # Un M4A, que la bibliothèque de LiteLLM ne lit pas, puis des octets qui ne sont pas de l'audio.
        for nom, type_contenu, octets in (("silence.m4a", "audio/mp4", recette("silence.m4a")),
                                          ("bruit.wav", "audio/wav", b"ceci n'est pas de l'audio")):
            with self.subTest(nom):
                self.modele.reinitialiser()

                reponse = self.transcrire(nom, type_contenu, octets)

                self.assertEqual(reponse.statut, 400, reponse.texte)
                self.assertEqual(reponse.json()["error"]["type"], "invalid_request_error")
                message = reponse.message_erreur()
                self.assertTrue(message.startswith("Fichier audio refusé par la passerelle LINAGORA"), message)
                for extrait in ("Formats acceptés", "Accepted formats", "WAV", "FLAC", "OGG"):
                    self.assertIn(extrait, message)
                self.assertEqual(self.modele.appels, [], "le fichier refusé est parti au modèle")

    def test_un_fichier_dont_la_duree_est_lisible_passe(self):
        self.modele.programmer_transcription(texte="Un silence.")
        octets = wav(secondes=2)

        reponse = self.transcrire("silence.wav", "audio/wav", octets)

        self.assertEqual(reponse.statut, 200, reponse.texte)
        self.assertEqual(reponse.json()["text"], "Un silence.")
        [appel] = self.modele.appels
        self.assertEqual(appel.fichier.octets, octets)
