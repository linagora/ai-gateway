"""La garde (infra/litellm/garde.py). Ses refus : la requête ne part pas au faux modèle, et l'appelant lit le texte du refus.
Ce qu'elle change dans une requête : la sortie demandée, telle que le faux modèle la reçoit. Son décompte des réponses en
flux : au tarif déclaré du modèle."""
import time

from support.audio import recette, wav
from support.banc import CONVERSATION, EMBEDDINGS, SORTIE_MAXIMALE, SORTIE_PLAFONNEE, CasBanc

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


class TestGardeSortie(CasBanc):
    # Ce qu'OpenCode demande à un modèle dont il connaît 262 144 jetons de sortie.
    TROP = 254298

    def assertSortieRecue(self, reponse, attendue):
        """La requête aboutit, et le faux modèle a reçu la sortie demandée sous ce nom et à cette valeur, et aucune autre."""
        self.assertEqual(reponse.statut, 200, reponse.texte)
        [appel] = self.modele.appels
        self.assertEqual({nom: appel.corps[nom] for nom in ("max_tokens", "max_completion_tokens") if nom in appel.corps}, attendue)

    def test_une_sortie_au_dela_du_maximum_du_modele_y_est_ramenee(self):
        for nom in ("max_tokens", "max_completion_tokens"):
            with self.subTest(nom):
                self.modele.reinitialiser()

                reponse = self.conversation(model=SORTIE_PLAFONNEE, **{nom: self.TROP})

                self.assertSortieRecue(reponse, {nom: SORTIE_MAXIMALE})

    def test_l_api_messages_aussi(self):
        reponse = self.passerelle.appeler("POST", "/v1/messages", {
            "model": SORTIE_PLAFONNEE, "max_tokens": self.TROP, "messages": [{"role": "user", "content": "Bonjour ?"}]})

        self.assertSortieRecue(reponse, {"max_tokens": SORTIE_MAXIMALE})

    def test_l_api_responses_aussi(self):
        reponse = self.passerelle.appeler("POST", "/v1/responses", {
            "model": SORTIE_PLAFONNEE, "max_output_tokens": self.TROP, "input": "Bonjour ?"})

        self.assertSortieRecue(reponse, {"max_tokens": SORTIE_MAXIMALE})

    def test_une_sortie_que_le_modele_accepte_ne_change_pas(self):
        for demande in ({"max_tokens": SORTIE_MAXIMALE}, {"max_completion_tokens": 300}, {}):
            with self.subTest(demande):
                self.modele.reinitialiser()

                reponse = self.conversation(model=SORTIE_PLAFONNEE, **demande)

                self.assertSortieRecue(reponse, demande)

    def test_un_modele_qui_ne_declare_pas_de_plafond_recoit_la_demande_telle_quelle(self):
        reponse = self.conversation(max_tokens=self.TROP)

        self.assertSortieRecue(reponse, {"max_tokens": self.TROP})


class TestGardeCoutEnFlux(CasBanc):
    def test_une_reponse_en_flux_est_comptee_au_tarif_declare_et_non_au_cout_annonce_par_le_fournisseur(self):
        # Tarif déclaré : 1 000 × 0,000001 + 500 × 0,000002 = 0,002, loin des 0,5 que le fournisseur annonce (usage.cost).
        cle = self.banc.creer_cle("sk-banc-cle-du-flux", "banc-flux")
        self.modele.programmer_conversation(jetons_entree=1000, jetons_sortie=500, cout=0.5)

        reponse = self.passerelle.appeler("POST", "/v1/chat/completions", {
            "model": CONVERSATION, "messages": [{"role": "user", "content": "Bonjour ?"}],
            "stream": True, "stream_options": {"include_usage": True}}, cle=cle)

        self.assertEqual(reponse.statut, 200, reponse.texte)
        self.assertAlmostEqual(self.depense_enregistree(cle), 0.002, places=6)

    def depense_enregistree(self, cle, delai=90):
        """Dépense de la clé, que LiteLLM écrit en base quelques secondes après la réponse."""
        fin = time.monotonic() + delai
        while True:
            depense = self.passerelle.administrer("GET", f"/key/info?key={cle}").json()["info"]["spend"]
            if depense or time.monotonic() > fin:
                return depense
            time.sleep(2)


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
