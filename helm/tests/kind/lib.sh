#!/usr/bin/env bash
# Fonctions d'aide de run.sh. Ce fichier est sourcé, pas exécuté.
# shellcheck shell=bash

passed=0
failed=0

log() {
  printf '%s %s\n' "$(date +%H:%M:%S)" "$*" | tee -a "$OUT/run.log" >&2
}

die() {
  log "ERROR: $*"
  exit 1
}

# check "ce qui est vrai" commande args...   Le code de sortie de la commande est le verdict ; sa sortie va dans
# checks-detail.log, sous une ligne qui nomme le contrôle. Renvoie toujours 0 : l'exécution continue, et en rend
# compte à la fin.
check() {
  local what=$1
  shift
  printf '\n### %s\n' "$what" >>"$OUT/checks-detail.log"
  if "$@" >>"$OUT/checks-detail.log" 2>&1; then
    passed=$((passed + 1))
    log "PASS $what"
    echo "PASS $what" >>"$OUT/results.txt"
  else
    failed=$((failed + 1))
    log "FAIL $what"
    echo "FAIL $what" >>"$OUT/results.txt"
  fi
  return 0
}

# must "ce qui doit marcher" commande args...   Lance la commande, et un échec arrête l'exécution : rien de ce qui
# suivrait n'aurait de sens. Aucune ligne PASS ou FAIL n'est écrite, à la différence de check.
must() {
  local what=$1
  shift
  log "..... $what"
  "$@" >>"$OUT/run.log" 2>&1 || die "$what"
}

# wait_for SECONDES "ce qu'on attend" commande args...   Lance la commande toutes les quelques secondes jusqu'à
# ce qu'elle réussisse.
wait_for() {
  local seconds=$1 what=$2
  shift 2
  local deadline=$((SECONDS + seconds))
  until "$@"; do
    if ((SECONDS >= deadline)); then
      echo "gave up waiting (${seconds}s) for: $what"
      return 1
    fi
    sleep 3
  done
}

# kubectl et helm, toujours sur le cluster de cette exécution avec son propre kubeconfig, jamais sur celui du shell.
k() { kubectl --kubeconfig "$KUBECONFIG" --context "kind-$CLUSTER" -n "$NS" "$@"; }
kc() { kubectl --kubeconfig "$KUBECONFIG" --context "kind-$CLUSTER" "$@"; }
hm() { helm --kubeconfig "$KUBECONFIG" --kube-context "kind-$CLUSTER" -n "$NS" "$@"; }
# Comme k, pour ce qu'on lit quand le cluster peut être cassé : on renonce après une minute au lieu d'attendre.
kq() { kubectl --request-timeout=60s --kubeconfig "$KUBECONFIG" --context "kind-$CLUSTER" -n "$NS" "$@"; }

# Appels depuis l'intérieur du cluster : le pod client a l'image de la passerelle, donc Python, et les scripts de
# la recette.
http() { k exec client -- python /scripts/appel-http.py "$@"; }

# La ligne de statut d'un appel (première ligne de la sortie d'appel-http.py), sans tube qui pourrait être interrompu.
status() {
  local out
  out=$(http "$@") || true
  printf '%s\n' "${out%%$'\n'*}"
}

# Une chat completion par le Service : chat CLÉ [MODÈLE] [CHAMPS JSON SUPPLÉMENTAIRES, avec une virgule en tête]
chat() {
  local key=$1 model=${2:-stub-chat} extra=${3:-}
  http --bearer "$key" \
    -d "{\"model\":\"$model\",\"messages\":[{\"role\":\"user\",\"content\":\"hello\"}]$extra}" \
    "$GATEWAY/v1/chat/completions"
}

# La base de la recette, par son propre pod.
sql() { k exec deploy/postgres -- psql -U litellm -d litellm -At -v ON_ERROR_STOP=1 -c "$1"; }

# count_is N "SQL"   /   count_at_least N "SQL" : la requête répond un nombre, et c'est N / au moins N.
count_is() {
  local got
  got=$(sql "$2")
  echo "got $got, wanted $1"
  [[ $got == "$1" ]]
}
count_at_least() {
  local got
  got=$(sql "$2")
  echo "got $got, wanted at least $1"
  [[ $got -ge $1 ]]
}

# status_is "200 401" http-args...   Le statut de l'appel est l'un des mots.
status_is() {
  local wanted=$1 got
  shift
  got=$(status "$@")
  echo "status $got, wanted one of: $wanted"
  [[ " $wanted " == *" $got "* ]]
}

gateway_pods() {
  k get pods -l "app.kubernetes.io/instance=$RELEASE,app.kubernetes.io/component=gateway" \
    -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}'
}

# file_has FICHIER MOTIF : le fichier a une ligne qui correspond (grep -q dans un tube interromprait celui qui écrit).
file_has() { grep -q -e "$2" "$1"; }

# job_log JOB FICHIER : les logs d'un Job, gardés dans un fichier.
job_log() { kq logs "job/$1" >"$2" 2>&1; }

# observe "ce qu'on regarde" commande args...   Consigne dans observations.txt ce que la commande affiche,
# quoi qu'elle fasse : pour ce que la recette veut savoir, et sur quoi elle ne rend pas de verdict.
observe() {
  local what=$1
  shift
  printf '\n### %s\n' "$what" >>"$OUT/observations.txt"
  "$@" >>"$OUT/observations.txt" 2>&1 || echo "(the command ended with status $?)" >>"$OUT/observations.txt"
  return 0
}

# Le modèle factice, l'amont de la passerelle : ce qu'il a reçu.
stub_requests() {
  local out
  out=$(http "http://stub:8080/__requests") || return 1
  printf '%s\n' "${out#*$'\n'}"
}
stub_clear() { http "http://stub:8080/__requests?clear=1" >/dev/null; }
