#!/usr/bin/env python3
"""Charge constante sur la passerelle, à lancer dans le cluster pendant que la recette tue un réplica. Bibliothèque
standard seulement.

    loadgen.py URL CLÉ SECONDES THREADS [--slow]

Chaque thread envoie des chat completions l'une après l'autre ; les threads démarrent à un quart de seconde d'écart,
pour que leurs appels ne se terminent pas tous en même temps. Une ligne "t=<s> ok=<n> failed=<n>" est affichée pour
chaque seconde où un appel a échoué ; la dernière ligne est "RESULT {json}", avec les totaux, les résultats par type
(un statut HTTP, ou le nom de l'erreur) et la plus longue suite de secondes sans aucun succès entre le premier succès
et la fin de la charge.
Avec --slow, le message contient le mot qui fait attendre deux secondes le modèle factice, pour que des appels soient
en cours.
"""

import collections
import json
import sys
import threading
import time
import urllib.error
import urllib.request


def main():
    url, key, seconds, threads = sys.argv[1], sys.argv[2], float(sys.argv[3]), int(sys.argv[4])
    slow = "--slow" in sys.argv[5:]
    body = json.dumps({
        "model": "stub-chat",
        "messages": [{"role": "user", "content": "slow" if slow else "hello"}],
    }).encode()
    started = time.monotonic()
    lock = threading.Lock()
    per_second = collections.defaultdict(lambda: [0, 0])
    outcomes = collections.Counter()

    def worker(index):
        time.sleep(index * 0.25)
        while time.monotonic() - started < seconds:
            request = urllib.request.Request(url, data=body, method="POST")
            request.add_header("Content-Type", "application/json")
            request.add_header("Authorization", "Bearer " + key)
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    response.read()
                    outcome = str(response.status)
            except urllib.error.HTTPError as error:
                error.read()
                outcome = str(error.code)
            except OSError as error:
                outcome = type(error).__name__
            second = int(time.monotonic() - started)
            with lock:
                outcomes[outcome] += 1
                per_second[second][0 if outcome == "200" else 1] += 1

    workers = [threading.Thread(target=worker, args=(index,)) for index in range(threads)]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join()
    first_success = min((second for second, (ok, _) in per_second.items() if ok), default=None)
    longest_gap, gap = 0, 0
    for second in sorted(per_second):
        ok, failed = per_second[second]
        if failed:
            print("t=%d ok=%d failed=%d" % (second, ok, failed), flush=True)
    if first_success is not None:
        for second in range(first_success, int(seconds) + 1):
            gap = 0 if per_second[second][0] else gap + 1
            longest_gap = max(longest_gap, gap)
    else:
        longest_gap = int(seconds) + 1
    total = sum(outcomes.values())
    print("RESULT " + json.dumps({
        "total": total,
        "ok": outcomes["200"],
        "failed": total - outcomes["200"],
        "outcomes": dict(outcomes),
        "longest_seconds_without_success": longest_gap,
    }), flush=True)


if __name__ == "__main__":
    main()
