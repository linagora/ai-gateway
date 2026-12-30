"""Le banc tel que les tests le voient : la passerelle, ses voisins factices, les modèles qu'elle sert et une clé d'application,
mis en place une seule fois pour tous les tests. Un cas de test hérite de CasBanc (voir README.md, « Ajouter les tests d'un
module »). Les adresses viennent de l'environnement du conteneur « banc » (infra/banc/docker-compose.yml)."""
import os
import unittest

from .courtier import Courtier
from .faux_modele import FauxModele
from .faux_service_quotas import FauxServiceQuotas
from .passerelle import Passerelle, formulaire

# Les voisins factices tournent dans le conteneur des tests, que la passerelle joint par son nom (infra/banc/docker-compose.yml).
HOTE = "banc"
PORT_MODELE = 9001
PORT_QUOTAS = 9002

CONVERSATION = "banc-conversation"
SORTIE_PLAFONNEE = "banc-sortie-plafonnee"
EMBEDDINGS = "banc-embeddings"
TRANSCRIPTION = "banc-transcription"
# Sortie maximale que déclare le modèle SORTIE_PLAFONNEE, en jetons.
SORTIE_MAXIMALE = 32768
# La clé que la passerelle présente au faux modèle, et celle d'une application qui appelle la passerelle : LiteLLM exige d'une
# clé choisie qu'elle commence par « sk- » et compte au moins seize caractères.
CLE_DU_FOURNISSEUR = "sk-banc-fournisseur"
CLE_DE_TEST = "sk-banc-cle-de-test"


def _reglage(nom):
    """Un réglage que donne l'environnement du conteneur des tests (infra/banc/docker-compose.yml)."""
    if nom not in os.environ:
        raise RuntimeError(f"{nom} absent de l'environnement : les tests se jouent dans le conteneur « banc » (./banc.sh tester)")
    return os.environ[nom]


def _modele(nom, mode, *, route="openai", faits=None, **tarifs):
    """Déclaration d'un modèle de la passerelle, comme POST /model/new : une route vers le faux modèle, aux tarifs donnés (la
    passerelle déclare toujours les siens), avec les faits que lit la garde (model_info)."""
    return {"model_name": nom, "model_info": {"mode": mode, **(faits or {})},
            "litellm_params": {"model": f"{route}/{nom}", "api_base": f"http://{HOTE}:{PORT_MODELE}/v1",
                               "api_key": CLE_DU_FOURNISSEUR, **tarifs}}


MODELES = [
    _modele(CONVERSATION, "chat", input_cost_per_token=0.000001, output_cost_per_token=0.000002),
    # Comme les modèles de conversation de Scaleway (declare-modeles-directs.py).
    _modele(SORTIE_PLAFONNEE, "chat", route="scaleway", faits={"max_output_tokens": SORTIE_MAXIMALE, "sortie_plafonnee": True},
            input_cost_per_token=0.000001, output_cost_per_token=0.000002),
    _modele(EMBEDDINGS, "embedding", input_cost_per_token=0.0000001, output_cost_per_token=0),
    _modele(TRANSCRIPTION, "audio_transcription", input_cost_per_second=0.0001),
]


class Banc:
    def __init__(self):
        self.passerelle = Passerelle(_reglage("BANC_PASSERELLE"), _reglage("LITELLM_MASTER_KEY"))
        self.modele = FauxModele(PORT_MODELE)
        self.quotas = FauxServiceQuotas(PORT_QUOTAS)
        self.courtier = Courtier(_reglage("BANC_COURTIER"), _reglage("BANC_COURTIER_UTILISATEUR"),
                                 _reglage("BANC_COURTIER_MOT_DE_PASSE"))
        self._demarre = False

    def demarrer(self):
        """Lance les voisins factices, attend la passerelle et le courtier, déclare les modèles et la clé de test.
        Sans effet à partir du deuxième appel, et sans conséquence sur une pile qui a déjà servi."""
        if self._demarre:
            return
        self.modele.demarrer()
        self.quotas.demarrer()
        self.passerelle.attendre()
        self.courtier.attendre()
        declares = {m["model_name"] for m in self.passerelle.administrer("GET", "/model/info").json()["data"]}
        for declaration in MODELES:
            if declaration["model_name"] not in declares:
                reponse = self.passerelle.administrer("POST", "/model/new", declaration)
                assert reponse.statut == 200, f"déclaration de {declaration['model_name']} : {reponse.statut} {reponse.texte}"
        self.passerelle.cle = self.creer_cle(CLE_DE_TEST, "banc-essai")
        self._demarre = True

    def creer_cle(self, cle, alias, **options):
        """Une clé d'application, limitée aux modèles du banc ; options : champs de POST /key/generate (metadata…). Une
        clé déjà créée par une pile qui a servi est remplacée."""
        self.passerelle.administrer("POST", "/key/delete", {"keys": [cle]})
        reponse = self.passerelle.administrer(
            "POST", "/key/generate", {"key": cle, "key_alias": alias, "models": [m["model_name"] for m in MODELES], **options})
        assert reponse.statut == 200, f"création de la clé {alias} : {reponse.statut} {reponse.texte}"
        return cle

    def reinitialiser(self):
        """Avant chaque test : les voisins factices oublient les appels reçus, reviennent à leurs réponses par défaut et
        écoutent de nouveau si un test les a arrêtés."""
        for voisin in (self.modele, self.quotas):
            voisin.reinitialiser()
            voisin.demarrer()


banc = Banc()


class CasBanc(unittest.TestCase):
    """Base d'un cas de test du banc : self.passerelle (client, avec la clé de test), self.modele et self.quotas (les voisins
    factices, remis à zéro avant chaque test), self.courtier (le RabbitMQ), self.banc (le banc, pour créer une clé)."""

    @classmethod
    def setUpClass(cls):
        banc.demarrer()
        cls.banc = banc
        cls.passerelle, cls.modele, cls.quotas, cls.courtier = banc.passerelle, banc.modele, banc.quotas, banc.courtier

    def setUp(self):
        banc.reinitialiser()

    def conversation(self, **corps):
        """POST /v1/chat/completions avec la clé de test : le modèle de conversation du banc et un message de l'utilisateur,
        plus les champs de corps (qui remplacent ceux-là s'ils portent le même nom)."""
        return self.passerelle.appeler("POST", "/v1/chat/completions", {
            "model": CONVERSATION, "messages": [{"role": "user", "content": "Bonjour ?"}], **corps})

    def transcrire(self, nom, type_contenu, octets, **champs):
        """POST /v1/audio/transcriptions avec la clé de test : le fichier (nom, type de contenu, octets) et le modèle de
        transcription du banc, plus les champs du formulaire donnés."""
        return self.passerelle.appeler("POST", "/v1/audio/transcriptions", multipart=formulaire(
            {"model": TRANSCRIPTION, **champs}, (nom, type_contenu, octets)))
