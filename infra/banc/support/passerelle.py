"""Client de la passerelle, tel qu'une application l'appelle : l'API compatible OpenAI de LiteLLM, servie sous /admin
(SERVER_ROOT_PATH) comme en production. Bibliothèque standard seule, comme les recettes de infra/scripts."""
import json
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass


@dataclass
class Reponse:
    """Réponse HTTP : statut, en-têtes (noms en minuscules) et corps brut."""

    statut: int
    en_tetes: dict
    corps: bytes

    @property
    def texte(self):
        return self.corps.decode()

    def json(self):
        return json.loads(self.corps)

    def message_erreur(self):
        """error.message d'une réponse d'erreur au format d'OpenAI, ou le texte vide si la réponse n'en a pas."""
        erreur = self.json().get("error") if self.corps else None
        message = erreur.get("message") if isinstance(erreur, dict) else None
        return message if isinstance(message, str) else ""

    def evenements(self):
        """Les lignes « data: » d'une réponse en flux (SSE), dans leur ordre : objets JSON, et la chaîne « [DONE] » qui
        clôt le flux."""
        evenements = []
        for ligne in self.texte.splitlines():
            if ligne.startswith("data:"):
                donnee = ligne[len("data:"):].strip()
                evenements.append(donnee if donnee == "[DONE]" else json.loads(donnee))
        return evenements


def formulaire(champs, fichier=None):
    """Corps multipart/form-data comme l'envoient les SDK OpenAI : les champs texte, puis le fichier (champ « file »),
    donné par (nom, type de contenu, octets). Rend (octets, valeur de l'en-tête Content-Type)."""
    frontiere = uuid.uuid4().hex
    corps = b"".join(
        f'--{frontiere}\r\nContent-Disposition: form-data; name="{nom}"\r\n\r\n{valeur}\r\n'.encode()
        for nom, valeur in champs.items()
    )
    if fichier is not None:
        nom_du_fichier, type_contenu, octets = fichier
        corps += (f'--{frontiere}\r\nContent-Disposition: form-data; name="file"; filename="{nom_du_fichier}"\r\n'
                  f"Content-Type: {type_contenu}\r\n\r\n").encode() + octets + b"\r\n"
    corps += f"--{frontiere}--\r\n".encode()
    return corps, f"multipart/form-data; boundary={frontiere}"


class Passerelle:
    """La passerelle sous test, jointe par le réseau, avec la clé de test d'une application (self.cle) ou la clé maître."""

    def __init__(self, url, cle_maitre):
        self.url = url.rstrip("/")
        self.cle_maitre = cle_maitre
        self.cle = None

    def appeler(self, methode, chemin, corps=None, *, cle=None, en_tetes=None, multipart=None, delai=60):
        """Appel HTTP : corps JSON, ou formulaire multipart (octets, Content-Type) de formulaire() ; cle, celle de test par
        défaut ; en_tetes s'ajoutent aux en-têtes. Un refus (4xx, 5xx) est une réponse comme une autre."""
        donnees, type_contenu = multipart or (json.dumps(corps).encode() if corps is not None else None, "application/json")
        requete = urllib.request.Request(
            self.url + chemin, data=donnees, method=methode,
            headers={"Authorization": f"Bearer {cle or self.cle}", "Content-Type": type_contenu, **(en_tetes or {})})
        try:
            with urllib.request.urlopen(requete, timeout=delai) as reponse:
                return Reponse(reponse.status, {k.lower(): v for k, v in reponse.headers.items()}, reponse.read())
        except urllib.error.HTTPError as erreur:
            return Reponse(erreur.code, {k.lower(): v for k, v in erreur.headers.items()}, erreur.read())

    def administrer(self, methode, chemin, corps=None):
        """Appel d'administration (modèles, clés), avec la clé maître."""
        return self.appeler(methode, chemin, corps, cle=self.cle_maitre)

    def attendre(self, delai=300):
        """Attend que la passerelle soit prête : jusqu'à sa base de données."""
        fin = time.monotonic() + delai
        while True:
            try:
                prete = self.appeler("GET", "/health/readiness", cle=self.cle_maitre, delai=10)
                if prete.statut == 200 and prete.json().get("db") == "connected":
                    return
            except (OSError, ValueError):
                pass
            if time.monotonic() > fin:
                raise TimeoutError(f"passerelle non prête après {delai} s : {self.url}")
            time.sleep(2)
