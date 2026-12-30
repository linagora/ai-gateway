"""Superset et son cache restent hors de portée des autres services : réseaux déclarés par docker-compose.yml."""
import json
import pathlib
import subprocess
import unittest

INFRA = pathlib.Path(__file__).resolve().parents[2]


class TestReseaux(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        commande = ["docker", "compose", "--env-file", ".env.example", "--profile", "portal", "config", "--format", "json"]
        cls.composition = json.loads(subprocess.run(commande, cwd=INFRA, check=True, capture_output=True, text=True).stdout)

    def voisins(self, service):
        """Services qui partagent un réseau avec celui-ci, donc qui peuvent le joindre."""
        reseaux = {nom: set(definition["networks"]) for nom, definition in self.composition["services"].items()}
        return {nom for nom in reseaux if nom != service and reseaux[nom] & reseaux[service]}

    def test_seuls_caddy_et_postgresql_joignent_superset_et_son_cache(self):
        self.assertEqual(self.voisins("superset"), {"caddy", "postgres", "redis"})
        self.assertEqual(self.voisins("redis"), {"caddy", "postgres", "superset"})

    def test_le_reseau_de_superset_n_a_pas_acces_a_internet(self):
        [reseau] = self.composition["services"]["superset"]["networks"]
        self.assertIs(self.composition["networks"][reseau].get("internal"), True)


if __name__ == "__main__":
    unittest.main()
