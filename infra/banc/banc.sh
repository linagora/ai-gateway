#!/usr/bin/env bash
# Banc des modules de la passerelle : monte la pile de docker-compose.yml, y joue les tests, la démonte. Voir README.md.
#   ./banc.sh                       monte la pile, joue tous les tests, la démonte (code de sortie : celui des tests)
#   ./banc.sh monter                monte la pile et la laisse en place
#   ./banc.sh tester [test...]      joue tous les tests contre la pile en place, ou ceux nommés (tests.test_garde.TestGardeAudio)
#   ./banc.sh journaux              journaux de tous les services de la pile
#   ./banc.sh demonter              démonte la pile et ses données
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# Les versions des images de LiteLLM et de PostgreSQL sont celles de ../.env.example, que lit aussi la production.
compose() { docker compose --env-file ../.env.example "$@"; }

monter() { compose up -d --wait; }

tester() {
  if [[ $# -eq 0 ]]; then
    compose exec -T banc python3 -m unittest discover -v -s tests -t .
  else
    compose exec -T banc python3 -m unittest -v "$@"
  fi
}

journaux() { compose logs --no-color --tail 200; }

demonter() { compose down --volumes --remove-orphans; }

# Un échec, du montage ou des tests, laisse les journaux de la pile avant qu'elle soit démontée.
nettoyer() {
  local statut=$?
  if [[ $statut -ne 0 ]]; then journaux || true; fi
  demonter
}

tout() {
  trap nettoyer EXIT
  monter
  tester "$@"
}

commande="${1:-tout}"
[[ $# -eq 0 ]] || shift
case "$commande" in
  tout | monter | tester | journaux | demonter) "$commande" "$@" ;;
  *) echo "usage : $0 [monter | tester [test...] | journaux | demonter]" >&2; exit 2 ;;
esac
