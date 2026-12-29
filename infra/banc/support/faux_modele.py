"""Faux modèle compatible OpenAI : ce que la passerelle appelle à la place d'un fournisseur. Il répond aux conversations
(en un bloc ou en flux SSE), aux embeddings et aux transcriptions, avec ce que le test lui a fait dire ; sans consigne, une
réponse fixe. Ce qu'il reçoit est dans appels : ce que la passerelle envoie au fournisseur, ou ce qu'elle ne lui envoie pas."""
import base64
import json
import re
import struct
import time
from dataclasses import dataclass, replace

from .faux import ServeurFactice, reponse_json


@dataclass
class _Conversation:
    texte: str = "Réponse du faux modèle."
    jetons_entree: int = 11
    jetons_sortie: int = 5
    cout: float = None


@dataclass
class _Embeddings:
    vecteurs: list = None
    jetons_entree: int = 7


@dataclass
class _Transcription:
    texte: str = "Transcription du faux modèle."
    duree: float = 1.0


class FauxModele(ServeurFactice):
    def __init__(self, port):
        super().__init__(port)
        self.reinitialiser()

    def reinitialiser(self):
        """Oublie les appels reçus et revient aux réponses par défaut."""
        super().reinitialiser()
        self._conversation, self._embeddings, self._transcription = _Conversation(), _Embeddings(), _Transcription()

    # Un nom que la réponse ne connaît pas (une faute de frappe) est refusé par replace : TypeError, jamais ignoré.
    def programmer_conversation(self, **reponse):
        """Ce que répondent les conversations : texte, jetons_entree et jetons_sortie (l'usage rendu), et cout, le coût que
        le fournisseur annonce dans l'usage (usage.cost, comme OpenRouter) ; sans cout, il n'en annonce pas."""
        self._conversation = replace(self._conversation, **reponse)

    def programmer_embeddings(self, **reponse):
        """Ce que répondent les embeddings : vecteurs (un par texte reçu, listes de nombres) et jetons_entree. Sans
        vecteurs, un vecteur fixe de quatre nombres par texte."""
        self._embeddings = replace(self._embeddings, **reponse)

    def programmer_transcription(self, **reponse):
        """Ce que répondent les transcriptions : texte et duree (en secondes)."""
        self._transcription = replace(self._transcription, **reponse)

    def traiter(self, appel):
        if appel.methode == "POST" and appel.chemin == "/v1/chat/completions":
            return self._repondre_conversation(appel.corps)
        if appel.methode == "POST" and appel.chemin == "/v1/embeddings":
            return self._repondre_embeddings(appel.corps)
        if appel.methode == "POST" and appel.chemin == "/v1/audio/transcriptions":
            return self._repondre_transcription(appel.champs)
        return reponse_json({"error": {"message": f"Route inconnue du faux modèle : {appel.methode} {appel.chemin}",
                                       "type": "invalid_request_error", "code": "404"}}, 404)

    def _repondre_conversation(self, corps):
        reponse = self._conversation
        usage = {"prompt_tokens": reponse.jetons_entree, "completion_tokens": reponse.jetons_sortie,
                 "total_tokens": reponse.jetons_entree + reponse.jetons_sortie}
        if reponse.cout is not None:
            usage["cost"] = reponse.cout
        identifiant, cree = f"chatcmpl-banc-{len(self.appels)}", int(time.time())

        def morceau(delta, fin=None, **plus):
            return {"id": identifiant, "object": "chat.completion.chunk", "created": cree, "model": corps["model"],
                    "choices": [{"index": 0, "delta": delta, "finish_reason": fin}], **plus}

        if not corps.get("stream"):
            return reponse_json({"id": identifiant, "object": "chat.completion", "created": cree, "model": corps["model"],
                                 "choices": [{"index": 0, "message": {"role": "assistant", "content": reponse.texte},
                                              "finish_reason": "stop"}],
                                 "usage": usage})
        morceaux = [morceau({"role": "assistant", "content": ""})]
        morceaux += [morceau({"content": mot}) for mot in re.findall(r"\S+\s*", reponse.texte)]
        morceaux.append(morceau({}, "stop"))
        if (corps.get("stream_options") or {}).get("include_usage"):
            morceaux.append({**morceau({}), "choices": [], "usage": usage})
        evenements = [f"data: {json.dumps(m)}\n\n".encode() for m in morceaux] + [b"data: [DONE]\n\n"]
        return 200, {"Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-cache"}, iter(evenements)

    def _repondre_embeddings(self, corps):
        textes = corps["input"] if isinstance(corps["input"], list) else [corps["input"]]
        vecteurs = self._embeddings.vecteurs or [[0.25 * (i + 1), -0.5, 0.125, 1.0] for i in range(len(textes))]
        jetons = self._embeddings.jetons_entree
        # Le format demandé : les SDK OpenAI demandent base64 (flottants sur 4 octets), sans format ce sont des nombres.
        base64_demande = corps.get("encoding_format") == "base64"
        donnees = [{"object": "embedding", "index": i,
                    "embedding": base64.b64encode(struct.pack(f"<{len(v)}f", *v)).decode() if base64_demande else v}
                   for i, v in enumerate(vecteurs)]
        return reponse_json({"object": "list", "data": donnees, "model": corps["model"],
                             "usage": {"prompt_tokens": jetons, "total_tokens": jetons}})

    def _repondre_transcription(self, champs):
        reponse = self._transcription
        # LiteLLM demande verbose_json pour avoir la durée, qui sert au prix de la transcription.
        if champs.get("response_format") == "verbose_json":
            return reponse_json({"task": "transcribe", "language": "french", "duration": reponse.duree,
                                 "text": reponse.texte, "segments": []})
        return reponse_json({"text": reponse.texte})
