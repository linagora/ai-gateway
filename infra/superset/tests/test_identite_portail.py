"""Superset n'accepte une requête que si le portail en a signé l'identité.

Depuis infra/, avec la version de PyJWT de l'image de Superset (superset/tests/requirements.txt) :
    python3 -m unittest discover -v -s superset/tests -t superset
"""
import datetime
import json
import logging
import pathlib
import time
import unittest
from unittest import mock

import jwt

import identite_portail

SECRET = "secret-de-test-de-trente-deux-caracteres-au-moins"
REFERENCE = json.loads(pathlib.Path(__file__).with_name("jeton-de-reference.json").read_text(encoding="utf-8"))


def signer(secret=SECRET, algorithme="HS256", **revendications):
    maintenant = int(time.time())
    base = {"iss": "portail", "aud": "superset", "sub": "hlefevre", "role": "reader", "iat": maintenant, "exp": maintenant + 120}
    return jwt.encode({cle: valeur for cle, valeur in {**base, **revendications}.items() if valeur is not None}, secret, algorithm=algorithme)


class TestIdentiteSignee(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.WARNING)
        self.addCleanup(logging.disable, logging.NOTSET)

    def demander(self, jeton=None, chemin="/stats/superset/welcome/", secret=SECRET, **en_tetes):
        """Rend le statut et l'environnement reçu par Superset (None si la requête ne l'a pas atteint)."""
        recus, statuts = [], []

        def superset(environ, start_response):
            recus.append(environ)
            start_response("200 OK", [])
            return [b"OK"]

        environ = {"PATH_INFO": chemin, **en_tetes}
        if jeton is not None:
            environ["HTTP_X_PORTAL_IDENTITY"] = jeton
        application = identite_portail.IdentiteSignee(superset, secret, chemins_libres={"/stats/health"})
        b"".join(application(environ, lambda statut, en_tetes_de_reponse: statuts.append(statut)))
        return statuts[0], recus[0] if recus else None

    def assert_refusee(self, resultat):
        self.assertEqual(resultat, ("403 Forbidden", None))

    def test_l_identite_signee_par_le_portail_arrive_a_superset(self):
        statut, environ = self.demander(signer(name="Hélène Lefèvre"))

        self.assertEqual(statut, "200 OK")
        self.assertEqual(environ[identite_portail.UTILISATEUR], "hlefevre")
        self.assertEqual((environ[identite_portail.IDENTITE]["role"], environ[identite_portail.IDENTITE]["name"]), ("reader", "Hélène Lefèvre"))

    def test_le_jeton_de_reference_que_signe_le_portail_est_accepte(self):
        signe_le = datetime.datetime.fromisoformat(REFERENCE["signeLe"])
        with mock.patch("jwt.api_jwt.datetime") as horloge:
            horloge.now.return_value = signe_le + datetime.timedelta(seconds=60)
            statut, environ = self.demander(REFERENCE["jeton"], secret=REFERENCE["secret"])

        self.assertEqual(statut, "200 OK")
        identite = environ[identite_portail.IDENTITE]
        self.assertEqual({"uid": identite["sub"], **{cle: identite[cle] for cle in ("role", "email", "name")}}, REFERENCE["identite"])

    def test_un_nom_ecrit_dans_un_en_tete_ne_suffit_pas(self):
        self.assert_refusee(self.demander())
        self.assert_refusee(self.demander(HTTP_X_PORTAL_USER="mmaudet", HTTP_X_PORTAL_ROLE="admin"))
        self.assert_refusee(self.demander("mmaudet"))

    def test_un_cookie_de_session_ne_suffit_pas(self):
        self.assert_refusee(self.demander(HTTP_COOKIE="superset_session=copie-d-une-session-valide"))

    def test_un_jeton_que_le_portail_n_a_pas_signe_est_refuse(self):
        self.assert_refusee(self.demander(signer(secret="un-autre-secret-de-trente-deux-caracteres-au-moins")))
        self.assert_refusee(self.demander(signer(secret=None, algorithme="none", role="admin")))

    def test_un_jeton_perime_ou_destine_a_un_autre_service_est_refuse(self):
        maintenant = int(time.time())
        self.assert_refusee(self.demander(signer(iat=maintenant - 300, exp=maintenant - 180)))
        self.assert_refusee(self.demander(signer(aud="litellm")))
        self.assert_refusee(self.demander(signer(iss="litellm")))

    def test_un_jeton_incomplet_est_refuse(self):
        for revendication in ("sub", "role", "exp", "aud", "iss"):
            with self.subTest(revendication):
                self.assert_refusee(self.demander(signer(**{revendication: None})))

    def test_seul_le_controle_de_sante_passe_sans_identite(self):
        self.assertEqual(self.demander(chemin="/stats/health")[0], "200 OK")
        for chemin in ("/stats/health/", "/stats/health/../login/", "/stats/healthcheck", "/health", "/stats/login/", "/stats/static/x.js"):
            with self.subTest(chemin):
                self.assert_refusee(self.demander(chemin=chemin))

    def test_superset_ne_demarre_pas_sans_secret(self):
        for secret in ("", "__GENERATE__"):
            with self.subTest(secret), self.assertRaises(ValueError):
                identite_portail.IdentiteSignee(lambda environ, start_response: [], secret)


if __name__ == "__main__":
    unittest.main()
