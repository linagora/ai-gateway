"""Faux service de quotas : le service que le module d'admission de la passerelle interrogera. Il n'a aucun comportement : il
répond 200 et un objet vide à tout appel, et note ce qu'il reçoit (appels). Le contrat de l'API (POST /v1/admission) et ses
règles viendront avec le module d'admission, qui apprendra à ce faux service à y répondre."""
from .faux import ServeurFactice, reponse_json


class FauxServiceQuotas(ServeurFactice):
    def traiter(self, appel):
        return reponse_json({})
