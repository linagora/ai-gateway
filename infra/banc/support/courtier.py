"""Courtier de messages du banc : le RabbitMQ officiel, lu par l'API HTTP de son greffon de gestion (management). Les tests
n'ont ainsi pas besoin d'un client AMQP ; le module de la passerelle qui publiera, lui, parlera AMQP à rabbitmq:5672.
Bibliothèque standard seule."""
import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request


class Courtier:
    def __init__(self, url, utilisateur, mot_de_passe):
        self.url = url.rstrip("/")
        self._autorisation = "Basic " + base64.b64encode(f"{utilisateur}:{mot_de_passe}".encode()).decode()

    def _appeler(self, methode, chemin, corps=None):
        """Appel de l'API de gestion, sur l'hôte virtuel par défaut ; rend la réponse JSON (ou None si elle est vide)."""
        requete = urllib.request.Request(
            f"{self.url}/api{chemin}", method=methode, data=json.dumps(corps).encode() if corps is not None else None,
            headers={"Authorization": self._autorisation, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(requete, timeout=30) as reponse:
                octets = reponse.read()
        except urllib.error.HTTPError as erreur:
            # La raison du refus est dans le corps de la réponse : sans elle, « 400 Bad Request » ne dit rien.
            raise RuntimeError(f"{methode} /api{chemin} : {erreur.code} {erreur.read().decode(errors='replace')}") from None
        return json.loads(octets) if octets else None

    def attendre(self, delai=120):
        """Attend que l'API de gestion réponde : elle démarre un peu après le courtier."""
        fin = time.monotonic() + delai
        while True:
            try:
                self._appeler("GET", "/overview")
                return
            except (OSError, RuntimeError, ValueError):
                if time.monotonic() > fin:
                    raise TimeoutError(f"courtier non prêt après {delai} s : {self.url}") from None
                time.sleep(2)

    def declarer_file(self, nom, echange):
        """Une file, liée à l'échange (créé au besoin, de type topic) : elle garde tout ce que l'échange reçoit. Vidée si elle
        existait."""
        echange_encode, file_encodee = urllib.parse.quote(echange, safe=""), urllib.parse.quote(nom, safe="")
        # Durables : RabbitMQ 4 refuse une file non durable que ne possède aucune connexion (observé sur la 4.3.8, 400 :
        # fonction « transient_nonexcl_queues » obsolète). La pile est démontée avec ses volumes : rien ne dure.
        self._appeler("PUT", f"/exchanges/%2F/{echange_encode}", {"type": "topic", "durable": True})
        self._appeler("PUT", f"/queues/%2F/{file_encodee}", {"durable": True, "auto_delete": False})
        self._appeler("DELETE", f"/queues/%2F/{file_encodee}/contents")
        self._appeler("POST", f"/bindings/%2F/e/{echange_encode}/q/{file_encodee}", {"routing_key": "#"})

    def publier(self, echange, cle_de_routage, charge):
        """Publie un message JSON sur l'échange ; vrai s'il a atteint au moins une file."""
        reponse = self._appeler(
            "POST", f"/exchanges/%2F/{urllib.parse.quote(echange, safe='')}/publish",
            {"properties": {}, "routing_key": cle_de_routage, "payload": json.dumps(charge), "payload_encoding": "string"})
        return reponse["routed"]

    def lire(self, file, nombre=100):
        """Retire de la file et rend ses messages (jusqu'à nombre) : dicts avec exchange, routing_key, properties, et
        payload décodé du JSON."""
        messages = self._appeler(
            "POST", f"/queues/%2F/{urllib.parse.quote(file, safe='')}/get",
            {"count": nombre, "ackmode": "ack_requeue_false", "encoding": "auto"})
        return [{**message, "payload": json.loads(message["payload"])} for message in messages]
