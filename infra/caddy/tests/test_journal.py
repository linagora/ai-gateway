"""Journal d'accès de Caddy : l'origine de chaque requête, jamais une clé, un cookie ni un paramètre d'adresse."""
import json
import pathlib
import re
import subprocess
import time
import unittest
import urllib.error
import urllib.request

INFRA = pathlib.Path(__file__).resolve().parents[2]
IMAGE = re.search(r"^CADDY_IMAGE=(\S+)", (INFRA / ".env.example").read_text(encoding="utf-8"), re.M)[1]
SECRET = "sk-secret-de-test"


def docker(*arguments):
    return subprocess.run(["docker", *arguments], check=True, capture_output=True, text=True).stdout.strip()


class TestJournal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        environnement = {
            "DOMAIN_API": "http://api.test",
            "DOMAIN_PORTAL": "http://portail.test",
            "ADMIN_ALLOWED_IPS": "192.0.2.1",
            "ACME_EMAIL": "essai@example.org",
        }
        variables = [mot for nom, valeur in environnement.items() for mot in ("-e", f"{nom}={valeur}")]
        cls.conteneur = docker("run", "-d", "-p", "127.0.0.1::80", "-v", f"{INFRA / 'caddy'}:/etc/caddy:ro", *variables, IMAGE)
        cls.addClassCleanup(docker, "rm", "-f", "-v", cls.conteneur)
        cls.adresse = "http://" + docker("port", cls.conteneur, "80/tcp").splitlines()[0]
        cls.codes = [
            cls.appel("api.test", "/v1/models"),
            cls.appel("api.test", "/key/list"),
            cls.appel("portail.test", "/admin/ui/"),
        ]
        cls.journal = cls.lire_journal(len(cls.codes))

    @classmethod
    def appel(cls, hote, chemin):
        """Code de réponse à une requête qui porte un secret partout où un client peut en mettre un."""
        entetes = {"Host": hote, "Authorization": f"Bearer {SECRET}", "Cookie": f"portal.session={SECRET}"}
        entetes |= {"x-api-key": SECRET, "User-Agent": SECRET, "Referer": f"http://{SECRET}/"}
        requete = urllib.request.Request(f"{cls.adresse}{chemin}?api_key={SECRET}", headers=entetes)
        for _ in range(50):
            try:
                return urllib.request.urlopen(requete, timeout=10).status
            except urllib.error.HTTPError as erreur:
                with erreur:
                    return erreur.code
            except OSError:  # Caddy n'écoute pas encore.
                time.sleep(0.2)
        raise AssertionError("Caddy ne répond pas : " + docker("logs", cls.conteneur))

    @classmethod
    def lire_journal(cls, lignes):
        """Caddy écrit la ligne une fois la réponse envoyée : attendre qu'elles y soient toutes."""
        for _ in range(50):
            journal = docker("exec", cls.conteneur, "cat", "/data/journal/acces.log")
            if len(journal.splitlines()) >= lignes:
                break
            time.sleep(0.1)
        return journal

    def test_une_ligne_par_requete_sur_les_deux_sites(self):
        lignes = [json.loads(ligne) for ligne in self.journal.splitlines()]
        self.assertEqual(
            [(ligne["request"]["host"], ligne["request"]["uri"], ligne["status"]) for ligne in lignes],
            list(zip(["api.test", "api.test", "portail.test"], ["/v1/models", "/key/list", "/admin/ui/"], self.codes)),
        )

    def test_seuls_les_champs_annonces_sont_ecrits(self):
        for ligne in map(json.loads, self.journal.splitlines()):
            self.assertEqual(set(ligne["request"]), {"remote_ip", "method", "host", "uri"})
            self.assertEqual(
                set(ligne), {"level", "ts", "logger", "msg", "request", "bytes_read", "duration", "size", "status"}
            )

    def test_aucun_secret_du_client(self):
        self.assertNotIn(SECRET, self.journal)

    def test_les_fichiers_sont_supprimes_apres_180_jours(self):
        configuration = json.loads(docker("exec", self.conteneur, "caddy", "adapt", "--config", "/etc/caddy/Caddyfile"))
        sorties = [journal["writer"] for nom, journal in configuration["logging"]["logs"].items() if nom != "default"]
        self.assertEqual([sortie["roll_keep_days"] for sortie in sorties], [180, 180])


if __name__ == "__main__":
    unittest.main()
