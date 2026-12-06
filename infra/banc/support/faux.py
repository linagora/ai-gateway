"""Base des voisins factices du banc : un serveur HTTP qui note chaque appel reçu et le fait traiter par la sous-classe.

Les voisins tournent dans le processus des tests : un test les programme et lit ce qu'ils ont reçu sans passer par le
réseau, et la passerelle les joint par le nom du conteneur « banc » (voir docker-compose.yml). Bibliothèque standard seule."""
import json
import threading
from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@dataclass
class Fichier:
    """Fichier d'un formulaire multipart."""

    nom: str
    type_contenu: str
    octets: bytes


@dataclass
class Appel:
    """Un appel reçu : en-têtes (noms en minuscules), corps JSON, ou champs et fichier d'un formulaire multipart."""

    methode: str
    chemin: str
    en_tetes: dict
    corps: object = None
    champs: dict = None
    fichier: Fichier = None


def reponse_json(corps, statut=200):
    """Réponse JSON d'un voisin : (statut, en-têtes, octets)."""
    return statut, {"Content-Type": "application/json"}, json.dumps(corps).encode()


def lire_formulaire(type_contenu, octets):
    """Champs texte et fichier d'un corps multipart/form-data : (dict, Fichier ou None)."""
    message = BytesParser(policy=HTTP).parsebytes(
        b"MIME-Version: 1.0\r\nContent-Type: " + type_contenu.encode() + b"\r\n\r\n" + octets)
    champs, fichier = {}, None
    for partie in message.iter_parts():
        nom = partie.get_param("name", header="content-disposition")
        contenu = partie.get_payload(decode=True)
        if partie.get_filename() is not None:
            fichier = Fichier(partie.get_filename(), partie.get_content_type(), contenu)
        else:
            champs[nom] = contenu.decode()
    return champs, fichier


class ServeurFactice:
    """Serveur HTTP factice. Les sous-classes écrivent traiter(appel), qui rend (statut, en-têtes, corps) : le corps est
    soit des octets, soit un itérable d'octets envoyés un à un (réponse en flux). appels garde ce qui a été reçu."""

    def __init__(self, port):
        self.port = port
        self.appels = []
        self._serveur = None

    def demarrer(self):
        """Écoute sur toutes les interfaces du conteneur ; sans effet si le serveur écoute déjà."""
        if self._serveur is not None:
            return
        self._serveur = ThreadingHTTPServer(("0.0.0.0", self.port), _Gestionnaire)
        self._serveur.factice = self
        threading.Thread(target=self._serveur.serve_forever, daemon=True).start()

    def arreter(self):
        """Ferme le port : les appels suivants sont refusés, comme ceux d'un service tombé."""
        if self._serveur is not None:
            self._serveur.shutdown()
            self._serveur.server_close()
            self._serveur = None

    def reinitialiser(self):
        """Oublie les appels reçus. Les sous-classes y remettent aussi leurs réponses par défaut."""
        self.appels = []

    def traiter(self, appel):
        raise NotImplementedError


class _Gestionnaire(BaseHTTPRequestHandler):
    # Une réponse par connexion : la fin d'une réponse en flux est la fin de la connexion.
    protocol_version = "HTTP/1.0"

    def do_GET(self):
        self._repondre()

    def do_POST(self):
        self._repondre()

    def _repondre(self):
        taille = int(self.headers.get("Content-Length") or 0)
        octets = self.rfile.read(taille) if taille else b""
        type_contenu = self.headers.get("Content-Type", "")
        appel = Appel(self.command, self.path, {nom.lower(): valeur for nom, valeur in self.headers.items()})
        if type_contenu.startswith("multipart/form-data"):
            appel.champs, appel.fichier = lire_formulaire(type_contenu, octets)
        elif octets:
            appel.corps = json.loads(octets)
        factice = self.server.factice
        factice.appels.append(appel)
        statut, en_tetes, corps = factice.traiter(appel)
        self.send_response(statut)
        for nom, valeur in en_tetes.items():
            self.send_header(nom, valeur)
        if isinstance(corps, bytes):
            self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        for morceau in [corps] if isinstance(corps, bytes) else corps:
            self.wfile.write(morceau)
            self.wfile.flush()

    def log_message(self, *arguments):
        """Pas de journal par requête : la sortie des tests reste lisible."""
