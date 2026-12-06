"""Fichiers audio des tests."""
import io
import wave
from pathlib import Path

# Fichiers audio de la recette (infra/litellm/recette), montés dans le conteneur des tests (infra/banc/docker-compose.yml).
RECETTE = "/recette"


def recette(nom):
    """Octets d'un fichier de la recette : extrait.ogg, un extrait parlé dont la passerelle lit la durée ; silence.m4a, un
    M4A dont elle ne la lit pas."""
    return Path(RECETTE, nom).read_bytes()


def wav(secondes):
    """Octets d'un WAV de silence (mono, 16 bits, 8 kHz) de la durée donnée : un format dont la passerelle lit la durée."""
    sortie = io.BytesIO()
    with wave.open(sortie, "wb") as fichier:
        fichier.setnchannels(1)
        fichier.setsampwidth(2)
        fichier.setframerate(8000)
        fichier.writeframes(b"\x00\x00" * 8000 * secondes)
    return sortie.getvalue()
