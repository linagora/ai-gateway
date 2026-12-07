#!/usr/bin/env python3
"""Un petit client HTTP pour la recette kind, lancé dans le cluster avec le Python de l'image de la passerelle, dont la
présence est sûre (on ne sait pas si l'image a curl). Bibliothèque standard seulement.

    appel-http.py [-X MÉTHODE] [-H 'Nom: valeur']... [--bearer CLÉ] [-d JSON] [--timeout SECONDES] URL

Affiche le statut sur la première ligne, puis le corps. Une connexion refusée ou un délai dépassé affiche "error NAME"
et sort avec le code 2. Avec --stream, le corps est lu jusqu'au bout et le nombre de lignes "data:" est affiché après
le statut.

Son nom porte un trait d'union pour qu'aucun import ne puisse le trouver : un script que Python exécute a son propre
dossier en tête du chemin de recherche des modules, et un fichier `http.py` à cet endroit prendrait la place du `http`
de la bibliothèque standard pour `urllib` et pour le modèle factice (constaté : "No module named 'http.client'; 'http'
is not a package").
"""

import argparse
import sys
import urllib.error
import urllib.request


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("-X", dest="method")
    parser.add_argument("-H", dest="headers", action="append", default=[])
    parser.add_argument("--bearer")
    parser.add_argument("-d", dest="data")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--stream", action="store_true")
    args = parser.parse_args()
    data = args.data.encode() if args.data is not None else None
    request = urllib.request.Request(args.url, data=data, method=args.method or ("POST" if data else "GET"))
    if data is not None:
        request.add_header("Content-Type", "application/json")
    if args.bearer:
        request.add_header("Authorization", "Bearer " + args.bearer)
    for header in args.headers:
        name, _, value = header.partition(":")
        request.add_header(name.strip(), value.strip())
    try:
        with urllib.request.urlopen(request, timeout=args.timeout) as response:
            status, body = response.status, response.read().decode(errors="replace")
    except urllib.error.HTTPError as error:
        status, body = error.code, error.read().decode(errors="replace")
    except OSError as error:
        print("error", type(error).__name__)
        return 2
    print(status)
    if args.stream:
        print("data-lines", sum(1 for line in body.splitlines() if line.startswith("data:")))
    print(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
