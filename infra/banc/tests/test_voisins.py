"""Les voisins du banc répondent : de quoi s'assurer, avant les tests d'un module, que le banc lui-même est en état."""
import json
import urllib.request

from support.banc import HOTE, PORT_QUOTAS, CasBanc


class TestVoisins(CasBanc):
    def appeler_le_service_de_quotas(self, demande):
        requete = urllib.request.Request(
            f"http://{HOTE}:{PORT_QUOTAS}/v1/admission", data=json.dumps(demande).encode(), method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(requete) as reponse:
            return reponse.status, json.load(reponse)

    def test_le_faux_service_de_quotas_repond_et_note_l_appel(self):
        demande = {"user": "email:alice@example.org", "service": "banc", "model": "banc-conversation", "initiator": "user"}

        self.assertEqual(self.appeler_le_service_de_quotas(demande), (200, {}))

        [appel] = self.quotas.appels
        self.assertEqual((appel.methode, appel.chemin, appel.corps), ("POST", "/v1/admission", demande))

    def test_un_voisin_arrete_par_un_test_est_de_retour_pour_le_test_suivant(self):
        self.quotas.arreter()
        with self.assertRaises(OSError):
            self.appeler_le_service_de_quotas({})

        self.banc.reinitialiser()  # ce que CasBanc fait avant chaque test

        self.assertEqual(self.appeler_le_service_de_quotas({}), (200, {}))

    def test_une_consigne_qu_un_voisin_ne_connait_pas_est_refusee(self):
        with self.assertRaises(TypeError):
            self.modele.programmer_conversation(textes="faute de frappe")

    def test_le_courtier_rend_les_messages_publies_sur_l_echange(self):
        self.courtier.declarer_file("banc-essai", "banc-essai")

        achemine = self.courtier.publier("banc-essai", "essai.un", {"type": "com.example.essai", "data": {"n": 1}})

        self.assertTrue(achemine)
        [message] = self.courtier.lire("banc-essai")
        self.assertEqual(message["routing_key"], "essai.un")
        self.assertEqual(message["payload"], {"type": "com.example.essai", "data": {"n": 1}})
