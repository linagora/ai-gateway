"""Identité transmise à Superset par le portail : un jeton signé, vérifié avant toute requête.

Le point de contrôle du portail (forward_auth de Caddy, caddy/portal-gate.caddy) joint à chaque requête vers /stats
l'en-tête X-Portal-Identity : un jeton JWT (HS256) signé avec PORTAL_IDENTITY_SECRET (portal/src/lib/identite-signee.ts),
valable deux minutes et pour Superset seulement. Sans lui, la requête est refusée, même avec un cookie de session valide :
un nom écrit dans un en-tête ou un cookie copié ne prouvent rien, un autre service du serveur peut les envoyer.
"""
import logging

import jwt

EN_TETE = "HTTP_X_PORTAL_IDENTITY"
# Clés de l'environnement WSGI posées après vérification. Aucun client ne peut les poser : un en-tête y devient HTTP_….
UTILISATEUR = "portail.utilisateur"
IDENTITE = "portail.identite"
LONGUEUR_MINIMALE_DU_SECRET = 32

journal = logging.getLogger(__name__)


class IdentiteSignee:
    """Intergiciel WSGI : ne laisse passer que les requêtes dont l'identité est signée par le portail."""

    def __init__(self, application, secret, chemins_libres=()):
        if len(secret) < LONGUEUR_MINIMALE_DU_SECRET:
            raise ValueError(f"PORTAL_IDENTITY_SECRET absent ou trop court ({LONGUEUR_MINIMALE_DU_SECRET} caractères au moins)")
        self.application = application
        self.secret = secret
        self.chemins_libres = frozenset(chemins_libres)

    def __call__(self, environ, start_response):
        if environ.get("PATH_INFO") in self.chemins_libres:
            return self.application(environ, start_response)
        try:
            identite = jwt.decode(environ.get(EN_TETE, ""), self.secret, algorithms=["HS256"], issuer="portail", audience="superset",
                                  options={"require": ["iss", "aud", "iat", "exp", "sub", "role"]})
        except jwt.InvalidTokenError as erreur:
            journal.warning("Requête refusée, sans identité signée par le portail (%s) : %r", type(erreur).__name__, environ.get("PATH_INFO"))
            corps = "Accès refusé : Superset s'ouvre depuis le portail. / Access denied: open Superset from the portal.\n".encode()
            start_response("403 Forbidden", [("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(corps))),
                                             ("Cache-Control", "no-store")])
            return [corps]
        environ[UTILISATEUR] = identite["sub"]
        environ[IDENTITE] = identite
        return self.application(environ, start_response)
