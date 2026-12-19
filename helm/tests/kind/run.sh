#!/usr/bin/env bash
# Installe le chart dans un cluster kind jetable, avec un minuscule modèle factice compatible avec OpenAI et un
# Postgres jetable, et contrôle ce à quoi sert le chart :
#
#   1. le chart s'installe, et une chat completion reçoit une réponse ;
#   2. avec un réplica tué, les appels reçoivent encore une réponse ;
#   3. le journal garde 30 jours, et la table journalière par utilisateur final est purgée au même rythme ;
#
# plus le Job qui migre la base avant les réplicas, les clés que l'autre Job enregistre (créées, laissées telles
# quelles, modifiées, renouvelées, supprimées), et ce que l'amont reçoit de l'utilisateur final.
#
#   helm/tests/kind/run.sh
#
# Nécessite docker, kind, kubectl, helm, jq et openssl, et un accès au réseau : le cluster tire les deux images que le
# chart épingle (celle de la passerelle, depuis ghcr.io, et celle de PostgreSQL, pour la purge et pour la base de la
# recette, depuis Docker Hub), par leurs condensats, comme n'importe quel cluster. Rien ne passe par le stockage
# d'images de Docker, que le `load` de kind ne traite pas de la même façon sur toutes les installations.
#
# Environnement :
#   OUTPUT_DIR           où les logs et les résultats sont gardés (par défaut : helm/tests/kind/out/<date>)
#   KEEP_CLUSTER=1       ne pas supprimer le cluster à la fin (son nom est dans la sortie ; le supprimer avec kind)
#   DOCKER_WAIT_SECONDS  combien de temps attendre la réponse du démon Docker (par défaut 900)
#   CLUSTER_NAME         le nom du cluster (par défaut twake-gateway-test-<random>) ; aucun autre n'est jamais supprimé
#   NODE_IMAGE           l'image du nœud, par étiquette et condensat (par défaut : celle qu'utilise kind v0.33.0,
#                        que le workflow installe)
#   UNTIL                s'arrêter après ce scénario (par défaut : les jouer tous, dans l'ordre) : install, names,
#                        answers, kill, keys, journal, upstream_default, keys_lifecycle, prune, retention, purge ou
#                        upstream_overrides. UNTIL=kill suffit pour les deux premiers points de la liste ci-dessus.
#
# Le code de sortie est 0 quand tous les contrôles ont réussi.

# shellcheck source-path=SCRIPTDIR
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../.." && pwd)
CHART=$REPO/helm/twake-gateway

RELEASE=gw
NS=gateway-test
FULLNAME=$RELEASE-twake-gateway
GATEWAY=http://$FULLNAME:4000
CLUSTER=${CLUSTER_NAME:-twake-gateway-test-$(openssl rand -hex 3)}
OUT=${OUTPUT_DIR:-$HERE/out/$(date +%Y%m%dT%H%M%S)}
KEEP_CLUSTER=${KEEP_CLUSTER:-0}
DOCKER_WAIT_SECONDS=${DOCKER_WAIT_SECONDS:-900}
# L'image de nœud par défaut de kind v0.33.0, lue dans le binaire de cette version, écrite explicitement ici pour
# qu'elle soit épinglée.
NODE_IMAGE=${NODE_IMAGE:-kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5}
WORKDIR=$(mktemp -d)
KUBECONFIG=$WORKDIR/kubeconfig
export KUBECONFIG
CLUSTER_CREATED=
# Dans l'ordre : chaque scénario s'appuie sur ce que les précédents ont laissé dans le cluster.
SCENARIOS=(install names answers kill keys journal upstream_default keys_lifecycle prune retention purge upstream_overrides)

mkdir -p "$OUT"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

# Secrets de cette exécution : ils vivent dans le cluster de la recette, et nulle part ailleurs.
MASTER_KEY=sk-master-$(openssl rand -hex 16)
SALT_KEY=sk-salt-$(openssl rand -hex 16)
DB_PASSWORD=$(openssl rand -hex 16)
UPSTREAM_KEY=upstream-$(openssl rand -hex 16)
KEY_ASSISTANT=sk-assistant-$(openssl rand -hex 16)
KEY_MAIL=sk-mail-$(openssl rand -hex 16)

collect() {
  [[ -n $CLUSTER_CREATED && -f $KUBECONFIG ]] || return 0
  log "collecting the state of the cluster into $OUT/cluster"
  mkdir -p "$OUT/cluster"
  {
    kq get nodes -o wide
    kq get all,pdb,cronjob,job,configmap -o wide
    kq get events --sort-by=.lastTimestamp
  } >"$OUT/cluster/state.txt" 2>&1 || true
  timeout 120 helm --kubeconfig "$KUBECONFIG" --kube-context "kind-$CLUSTER" -n "$NS" get values "$RELEASE" \
    >"$OUT/cluster/helm-values.yaml" 2>&1 || true
  kq get configmap "$FULLNAME-config" -o jsonpath='{.data.config\.yaml}' >"$OUT/cluster/config.yaml" 2>&1 || true
  local pod
  for pod in $(kq get pods -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null); do
    kq logs "$pod" --all-containers --tail=400 >"$OUT/cluster/log-$pod.txt" 2>&1 || true
  done
  job_log "$FULLNAME-keys" "$OUT/cluster/log-job-keys-last.txt" || true
  job_log "$FULLNAME-migrate" "$OUT/cluster/log-job-migrate-last.txt" || true
}

cleanup() {
  local status=$?
  collect
  if [[ -n $CLUSTER_CREATED && $KEEP_CLUSTER != 1 ]]; then
    log "deleting the cluster $CLUSTER, and only it"
    kind delete cluster --name "$CLUSTER" --kubeconfig "$KUBECONFIG" >>"$OUT/run.log" 2>&1 ||
      log "could not delete $CLUSTER: delete it by hand with: kind delete cluster --name $CLUSTER"
  elif [[ -n $CLUSTER_CREATED ]]; then
    log "the cluster $CLUSTER is kept: kind export kubeconfig --name $CLUSTER --kubeconfig <file>"
  fi
  rm -rf "$WORKDIR"
  exit "$status"
}
trap cleanup EXIT

# --- avant le cluster ------------------------------------------------------------------------------------------

pinned_image() { # l'image que rend un template du chart
  helm template pin "$CHART" -f "$CHART/ci/full-values.yaml" --show-only "templates/$1" 2>/dev/null |
    awk '/image:/ {gsub(/"/, "", $2); print $2; exit}'
}

preflight() {
  local tool
  for tool in docker kind kubectl helm jq openssl; do
    command -v "$tool" >/dev/null || die "$tool is not installed"
  done
  # Les images de la recette sont celles que le chart épingle : celle de la passerelle pour le modèle factice et pour
  # le client aussi (elle a Python), celle de PostgreSQL pour la base de la recette.
  LITELLM_REF=$(pinned_image deployment.yaml)
  POSTGRES_REF=$(pinned_image cronjob-purge.yaml)
  [[ $LITELLM_REF == *@sha256:* && $POSTGRES_REF == *@sha256:* ]] ||
    die "the chart does not pin both images by digest: '$LITELLM_REF' '$POSTGRES_REF'"
  log "the chart pins $LITELLM_REF and $POSTGRES_REF"
  [[ -z ${UNTIL:-} ]] || printf '%s\n' "${SCENARIOS[@]}" | grep -qx -e "$UNTIL" ||
    die "UNTIL=$UNTIL is not a scenario (${SCENARIOS[*]})"
  wait_for "$DOCKER_WAIT_SECONDS" "the Docker daemon to answer" timeout 120 docker info >/dev/null ||
    die "the Docker daemon does not answer"
  kind get clusters >"$WORKDIR/clusters" 2>/dev/null || true
  if grep -qx "$CLUSTER" "$WORKDIR/clusters"; then
    die "a cluster named $CLUSTER exists already: this run never touches a cluster it did not make"
  fi
}

make_cluster() {
  CLUSTER_CREATED=1
  # kind laisse 30 secondes au nœud pour démarrer : une machine chargée, ou un démon Docker lent, peut le dépasser,
  # donc une tentative qui échoue garde son nœud (--retain) pour ses logs de démarrage, est supprimée, puis refaite.
  local attempt started
  for attempt in 1 2 3; do
    log "creating the kind cluster $CLUSTER (attempt $attempt of 3)"
    started=$SECONDS
    if kind create cluster --name "$CLUSTER" --image "$NODE_IMAGE" --kubeconfig "$KUBECONFIG" --retain --wait 600s \
      >>"$OUT/run.log" 2>&1; then
      log "the cluster was created in $((SECONDS - started)) s"
      break
    fi
    log "kind could not create the cluster (attempt $attempt, after $((SECONDS - started)) s)"
    timeout 300 docker logs "$CLUSTER-control-plane" >"$OUT/kind-node-boot-$attempt.log" 2>&1 || true
    kind delete cluster --name "$CLUSTER" --kubeconfig "$KUBECONFIG" >>"$OUT/run.log" 2>&1 || true
    [[ $attempt -lt 3 ]] || die "kind could not create the cluster"
  done
  kc version >"$OUT/kubernetes-version.txt" 2>&1 || true
}

# --- ce dont la recette a besoin autour du chart -----------------------------------------------------------------

# Le compte `default` d'un espace de noms n'existe pas dès que l'espace de noms existe : le contrôleur des comptes de
# service le crée un peu après, et l'API refuse un pod créé avant lui, ce que fait la recette pour son pod `client`
# (constaté sur une machine très chargée : « serviceaccount "default" not found »).
default_account_exists() { k get serviceaccount default >/dev/null 2>&1; }

prepare_cluster() {
  kc create namespace "$NS"
  k create secret generic gateway-auth --from-literal=master-key="$MASTER_KEY" --from-literal=salt-key="$SALT_KEY"
  k create secret generic gateway-db --from-literal=username=litellm --from-literal=password="$DB_PASSWORD"
  k create secret generic upstream-account \
    --from-literal=api-base="http://stub:8080/v1" --from-literal=api-key="$UPSTREAM_KEY"
  k create secret generic app-assistant --from-literal=key="$KEY_ASSISTANT"
  k create secret generic app-mail --from-literal=key="$KEY_MAIL"
  k create configmap scripts --from-file="$HERE/stub-model.py" --from-file="$HERE/appel-http.py" --from-file="$HERE/loadgen.py"
  wait_for 300 "the default ServiceAccount of the namespace" default_account_exists || return 1

  # `must` appelle cette fonction dans une liste `||`, où `set -e` ne joue pas : sans ce `return`, un échec ici ne se
  # verrait qu'à la dernière commande de la fonction.
  k apply -f - <<EOF || return 1
apiVersion: apps/v1
kind: Deployment
metadata: {name: postgres}
spec:
  replicas: 1
  strategy: {type: Recreate}
  selector: {matchLabels: {app: postgres}}
  template:
    metadata: {labels: {app: postgres}}
    spec:
      containers:
        - name: postgres
          image: $POSTGRES_REF
          env:
            - {name: POSTGRES_DB, value: litellm}
            - {name: POSTGRES_USER, value: litellm}
            - name: POSTGRES_PASSWORD
              valueFrom: {secretKeyRef: {name: gateway-db, key: password}}
          ports: [{containerPort: 5432}]
          readinessProbe:
            exec: {command: [pg_isready, -U, litellm, -d, litellm]}
            periodSeconds: 3
          volumeMounts: [{name: data, mountPath: /var/lib/postgresql}]
      volumes: [{name: data, emptyDir: {}}]
---
apiVersion: v1
kind: Service
metadata: {name: postgres}
spec:
  selector: {app: postgres}
  ports: [{port: 5432}]
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: stub}
spec:
  replicas: 1
  selector: {matchLabels: {app: stub}}
  template:
    metadata: {labels: {app: stub}}
    spec:
      containers:
        - name: stub
          image: $LITELLM_REF
          command: [python, /scripts/stub-model.py]
          env:
            - name: UPSTREAM_API_KEY
              valueFrom: {secretKeyRef: {name: upstream-account, key: api-key}}
          ports: [{containerPort: 8080}]
          readinessProbe:
            tcpSocket: {port: 8080}
            periodSeconds: 3
          volumeMounts: [{name: scripts, mountPath: /scripts}]
      volumes: [{name: scripts, configMap: {name: scripts}}]
---
apiVersion: v1
kind: Service
metadata: {name: stub}
spec:
  selector: {app: stub}
  ports: [{port: 8080}]
---
apiVersion: v1
kind: Pod
metadata: {name: client}
spec:
  containers:
    - name: client
      image: $LITELLM_REF
      command: [sleep, "86400"]
      volumeMounts: [{name: scripts, mountPath: /scripts}]
  volumes: [{name: scripts, configMap: {name: scripts}}]
EOF
  # Le nœud tire ici les deux images, dont celle de la passerelle, une grosse, sur le réseau de la machine, quel qu'il
  # soit : d'où ces délais larges.
  k rollout status deploy/postgres --timeout=1500s
  k rollout status deploy/stub --timeout=1500s
  k wait --for=condition=Ready pod/client --timeout=1500s
}

helm_up() { # helm_up FICHIER_LOG [args de helm] : installe ou met à niveau la release avec les valeurs de la recette
  local logfile=$1
  shift
  hm upgrade --install "$RELEASE" "$CHART" -f "$HERE/values.yaml" "$@" --wait --timeout 40m >"$OUT/$logfile" 2>&1
}

# --- 1. le chart s'installe, et une chat completion reçoit une réponse ----------------------------------------------

answers_with_the_stub() { # answers_with_the_stub CLÉ [MODÈLE]
  local answer
  answer=$(chat "$@") || return 1
  echo "$answer"
  [[ ${answer%%$'\n'*} == 200 ]] && grep -q "Hello from the stub" <<<"$answer"
}

streams_to_the_end() {
  local answer
  answer=$(http --bearer "$KEY_ASSISTANT" --stream \
    -d '{"model":"stub-chat","stream":true,"stream_options":{"include_usage":true},"messages":[{"role":"user","content":"hello"}]}' \
    "$GATEWAY/v1/chat/completions") || return 1
  echo "$answer"
  [[ ${answer%%$'\n'*} == 200 ]] && grep -q 'data: \[DONE\]' <<<"$answer"
}

stub_got_the_providers_key() {
  stub_clear
  chat "$KEY_ASSISTANT" >/dev/null
  stub_requests | jq -e --arg key "Bearer $UPSTREAM_KEY" '
    .requests | map(select(.path == "/v1/chat/completions")) | last
    | .headers.authorization == $key and .body.model == "stub-model"'
}

ready_replicas_are() {
  local got
  got=$(k get deploy "$FULLNAME" -o jsonpath='{.status.readyReplicas}')
  echo "ready replicas: $got, wanted $1"
  [[ $got == "$1" ]]
}

endpoints_are() { # les adresses prêtes où le Service envoie les appels (l'API Endpoints est dépréciée depuis la 1.33)
  local got
  got=$(k get endpointslices -l "kubernetes.io/service-name=$FULLNAME" -o json |
    jq '[.items[].endpoints[]? | select(.conditions.ready == true) | .addresses[]] | length')
  echo "ready addresses of the Service: $got, wanted $1"
  [[ $got -eq $1 ]]
}

job_succeeded() { # job_succeeded NOM : le Job est allé jusqu'au bout, une fois
  local got
  got=$(k get "job/$1" -o jsonpath='{.status.succeeded}')
  echo "succeeded: $got, wanted 1"
  [[ $got == 1 ]]
}

migrated_before_the_replicas() { # le Job s'est terminé avant la création du premier réplica
  local done_at first_pod
  done_at=$(k get job "$FULLNAME-migrate" -o jsonpath='{.status.completionTime}')
  first_pod=$(k get pods -l "app.kubernetes.io/instance=$RELEASE,app.kubernetes.io/component=gateway" \
    -o jsonpath='{range .items[*]}{.metadata.creationTimestamp}{"\n"}{end}' | sort | head -1)
  echo "the Job completed at $done_at, the first replica was created at $first_pod"
  [[ -n $done_at && -n $first_pod ]] && [[ ! $done_at > $first_pod ]]
}

replicas_leave_the_schema_alone() {
  local pod value
  for pod in $(gateway_pods); do
    value=$(k exec "$pod" -- printenv DISABLE_SCHEMA_UPDATE)
    echo "$pod: DISABLE_SCHEMA_UPDATE=$value"
    [[ $value == true ]] || return 1
  done
}

replica_database_lines() { # ce que chaque réplica a consigné sur la base, les migrations et le schéma
  local pod
  for pod in $(gateway_pods); do
    echo "--- $pod"
    kq logs "$pod" | grep -i -e migrat -e prisma -e schema | head -20 || true
  done
}

scenario_install() {
  check "the chart installs, hook Jobs included (helm install --wait)" helm_up helm-install.log
  hm status "$RELEASE" -o json | jq -e '.info.status == "deployed"' >/dev/null || die "the release is not deployed: nothing after this would mean anything"
  check "two replicas are ready" ready_replicas_are 2
  check "both replicas are in the endpoints of the Service" endpoints_are 2
  job_log "$FULLNAME-migrate" "$OUT/migrate-job-install.log" || true
  check "the migration Job ran to its end" job_succeeded "$FULLNAME-migrate"
  check "the migration Job says its setup is complete" file_has "$OUT/migrate-job-install.log" "Setup complete"
  check "the database is migrated before the first replica exists" migrated_before_the_replicas
  check "the replicas leave the schema alone" replicas_leave_the_schema_alone
  observe "what the replicas say of the database at start" replica_database_lines
  job_log "$FULLNAME-keys" "$OUT/keys-job-install.log" || true
  check "the Job registered the two keys" file_has "$OUT/keys-job-install.log" "done: 2 created"
  observe "versions in the image of the gateway (Python, uvicorn, LiteLLM)" k exec client -- python -c \
    "import sys, importlib.metadata as m; print('python', sys.version.split()[0]); print('uvicorn', m.version('uvicorn')); print('litellm', m.version('litellm'))"
  observe "the Prisma CLI in the image of the gateway" k exec client -- ls -l /opt/prisma/binaries/node_modules/.bin/prisma
  observe "curl in the image of the gateway" k exec client -- sh -c 'command -v curl || echo "no curl"'
}

# --- les noms de ce que le chart crée tiennent dans ce que le serveur d'API permet -----------------------------------

LONG_NAME=$(printf 'a%.0s' {1..45})-$(printf 'b%.0s' {1..17}) # 63 caractères, le plus long nom que le chart construit

renders_for_a_long_name_and_the_api_server_accepts_it() {
  helm template "$RELEASE" "$CHART" -n "$NS" -f "$HERE/values.yaml" --set fullnameOverride="$LONG_NAME" \
    >"$WORKDIR/long-name.yaml" || return 1
  k apply --dry-run=server -f "$WORKDIR/long-name.yaml"
}

api_server_refuses_a_long_cronjob_name() { # la limite est celle du serveur d'API, pas celle du chart
  local name out
  name=$(printf 'c%.0s' $(seq 1 53))
  if out=$(k create cronjob "$name" --image=x --schedule='* * * * *' --dry-run=server 2>&1); then
    echo "the API server accepted a CronJob named with 53 characters: $out"
    return 1
  fi
  echo "$out"
  grep -q "52" <<<"$out"
}

scenario_names() {
  check "the API server accepts every object of the chart for a name of 63 characters" \
    renders_for_a_long_name_and_the_api_server_accepts_it
  check "the API server refuses a CronJob named with 53 characters: the limit the chart's names stay under" \
    api_server_refuses_a_long_cronjob_name
}

scenario_answers() {
  check "a chat completion is answered, with the words of the stub" answers_with_the_stub "$KEY_ASSISTANT"
  check "a streamed chat completion goes to its end" streams_to_the_end
  check "the stub received the account of the provider and its own name of the model" stub_got_the_providers_key
  check "a wrong key is refused (401)" status_is "401" --bearer sk-wrong-0123456789abcdef "$GATEWAY/v1/models"
  check "the key of an app lists the models (200)" status_is "200" --bearer "$KEY_ASSISTANT" "$GATEWAY/v1/models"
  check "the key of an app cannot reach the admin API (401 or 403)" status_is "401 403" --bearer "$KEY_ASSISTANT" "$GATEWAY/key/list"
  check "the key restricted to stub-chat cannot call gpt-4o (400, 401 or 403)" status_is "400 401 403" \
    --bearer "$KEY_MAIL" -d '{"model":"gpt-4o","messages":[{"role":"user","content":"hi"}]}' "$GATEWAY/v1/chat/completions"
  check "the guard of the gateway is loaded: a request with fallbacks is refused (400)" status_is "400" \
    --bearer "$KEY_ASSISTANT" -d '{"model":"stub-chat","messages":[{"role":"user","content":"hi"}],"fallbacks":["gpt-4o"]}' \
    "$GATEWAY/v1/chat/completions"
  check "the guard refuses extra_body too (400)" status_is "400" \
    --bearer "$KEY_ASSISTANT" -d '{"model":"stub-chat","messages":[{"role":"user","content":"hi"}],"extra_body":{"x":1}}' \
    "$GATEWAY/v1/chat/completions"
}

keys_have_their_shape() {
  local list
  list=$(http --bearer "$MASTER_KEY" "$GATEWAY/key/list?return_full_object=true&size=100") || return 1
  echo "${list#*$'\n'}" | jq '[.keys[] | {key_alias, metadata, models, allowed_routes, key_type}]' >"$OUT/keys-registered.json"
  echo "${list#*$'\n'}" | jq -e '
    [.keys[] | select(.key_alias == "assistant" or .key_alias == "mail")] as $keys
    | ($keys | length) == 2
    and ($keys | map(select(.key_alias == "assistant"))[0]
         | .metadata.service == "twake-assistant" and .metadata.managed_by == "twake-gateway:'"$FULLNAME"'"
           and .allowed_routes == ["llm_api_routes"])
    and ($keys | map(select(.key_alias == "mail"))[0]
         | .metadata.service == "twake-mail" and .models == ["stub-chat"])'
}

# CONTRIBUTING.md demande de vérifier le schéma d'un point d'accès dans le document OpenAPI de la version déployée
# avant de coder contre lui : le script des clés (files/provision-keys.py) envoie ces champs, donc la passerelle
# déployée doit les connaître.
api_knows_the_fields_of_the_key_script() {
  local doc
  doc=$(http --bearer "$MASTER_KEY" "$GATEWAY/openapi.json") || return 1
  [[ ${doc%%$'\n'*} == 200 ]] || { echo "status ${doc%%$'\n'*}, wanted 200"; return 1; }
  printf '%s\n' "${doc#*$'\n'}" >"$OUT/openapi.json"
  jq -r '"OpenAPI document of LiteLLM " + .info.version' "$OUT/openapi.json"
  jq -e '
    def body_fields($path):
      .paths[$path].post.requestBody.content["application/json"].schema["$ref"] as $ref
      | .components.schemas[($ref | split("/") | last)].properties | keys;
    (body_fields("/key/generate") | contains(["key", "key_alias", "key_type", "models", "metadata"]))
    and (body_fields("/key/update") | contains(["key", "models", "metadata", "allowed_routes"]))
    and (body_fields("/key/delete") | contains(["keys"]))
    and (.paths["/key/list"].get.parameters | map(.name) | contains(["page", "size", "return_full_object"]))
  ' "$OUT/openapi.json"
}

scenario_keys() {
  check "the OpenAPI document of the deployed gateway has the fields the key script sends" \
    api_knows_the_fields_of_the_key_script
  check "each key carries its service, the mark of the chart, and the model routes only" keys_have_their_shape
}

# --- le journal, et où un utilisateur final est écrit ----------------------------------------------------------------

# Les tables de la base qui contiennent une valeur après un appel : une ligne par table, avec le nombre de lignes.
tables_holding() {
  k exec deploy/postgres -- pg_dump -U litellm -d litellm --data-only --no-owner |
    awk -v needle="$1" '
      /^COPY / { table = $2 }
      /^\\\.$/ { table = "" }
      index($0, needle) && table != "" { count[table]++ }
      END { for (t in count) print count[t], t }' | sort -k2
}

only_covered_tables() { # l'utilisateur final n'est que dans ces tables
  ! grep -v -e LiteLLM_SpendLogs -e LiteLLM_DailyEndUserSpend -e LiteLLM_EndUserTable "$1"
}

scenario_journal() {
  chat "$KEY_ASSISTANT" stub-chat ',"user":"typed-user-1"' >"$OUT/call-typed-user-1.txt" || true
  check "the journal gets a row for the call, with the end user it was given" \
    wait_for 180 "a journal row of typed-user-1" count_at_least 1 "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE end_user = 'typed-user-1'"
  check "that row names the key by its alias" count_at_least 1 \
    "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE end_user = 'typed-user-1' AND metadata::text LIKE '%\"user_api_key_alias\": \"assistant\"%'"
  sql "SELECT metadata::text FROM \"LiteLLM_SpendLogs\" WHERE end_user = 'typed-user-1' ORDER BY \"startTime\" DESC LIMIT 1" >"$OUT/journal-row-metadata.json" 2>&1 || true
  check "the daily table per end user has today's row of the end user" \
    wait_for 180 "the daily row" count_at_least 1 "SELECT count(*) FROM \"LiteLLM_DailyEndUserSpend\" WHERE end_user_id = 'typed-user-1'"
  observe "the end user table, row of typed-user-1" \
    sql "SELECT row_to_json(t)::text FROM \"LiteLLM_EndUserTable\" t WHERE user_id = 'typed-user-1'"
  observe "the daily table per end user, rows of typed-user-1" \
    sql "SELECT row_to_json(t)::text FROM \"LiteLLM_DailyEndUserSpend\" t WHERE end_user_id = 'typed-user-1'"
  tables_holding typed-user-1 >"$OUT/tables-holding-the-end-user.txt" 2>&1 || true
  log "tables that hold the end user after one call: $(tr '\n' ';' <"$OUT/tables-holding-the-end-user.txt")"
  check "the end user is written in the tables the retention covers, and in no other" only_covered_tables "$OUT/tables-holding-the-end-user.txt"
}

# --- ce que l'amont reçoit de l'utilisateur final --------------------------------------------------------------------

upstream_call() { # upstream_call MODÈLE UTILISATEUR [EN-TÊTE]... : un appel, et la requête que le modèle factice en a
  # reçue, en JSON
  local model=$1 user=$2
  shift 2
  local headers=() header
  for header in "$@"; do headers+=(-H "$header"); done
  stub_clear
  # Le corps porte aussi, dans `metadata`, le détail du service et l'initiateur, comme le prévoient les contrats.
  local body="{\"model\":\"$model\",\"user\":\"$user\",\"metadata\":{\"service_detail\":\"detail-in-body\",\"initiator\":\"initiator-in-body\"},\"messages\":[{\"role\":\"user\",\"content\":\"hello\"}]}"
  http --bearer "$KEY_ASSISTANT" ${headers[@]+"${headers[@]}"} -d "$body" "$GATEWAY/v1/chat/completions" >/dev/null || true
  stub_requests | jq '.requests | map(select(.path == "/v1/chat/completions")) | last'
}

scenario_upstream_default() {
  local seen
  seen=$(upstream_call stub-chat typed-user-2 "x-litellm-customer-id: customer-2" "x-twake-service-detail: detail-2" \
    "x-twake-initiator: initiator-2") || true
  echo "$seen" >"$OUT/upstream-default-stub-chat.json"
  check "default config, a model name outside OpenAI's catalog: the upstream receives no user" \
    jq -e '.body | has("user") | not' <<<"$seen"
  check "default config: the upstream receives no x-litellm-customer-id" \
    jq -e '.headers | has("x-litellm-customer-id") | not' <<<"$seen"
  check "default config: the upstream receives neither x-twake-service-detail nor x-twake-initiator" \
    jq -e '.headers | (has("x-twake-service-detail") or has("x-twake-initiator")) | not' <<<"$seen"
  check "default config: the upstream receives no metadata" \
    jq -e '.body | has("metadata") | not' <<<"$seen"
  seen=$(upstream_call gpt-4o typed-user-3) || true
  echo "$seen" >"$OUT/upstream-default-gpt-4o.json"
  check "default config, a model named like one of OpenAI's catalog: the upstream receives no user either" \
    jq -e '.body | has("user") | not' <<<"$seen"
  seen=$(upstream_call gpt-4o-keeps-user typed-user-7) || true
  echo "$seen" >"$OUT/upstream-default-gpt-4o-keeps-user.json"
  check "a model that sets an empty additional_drop_params gets the user to the upstream: the default of the chart is what removes it" \
    jq -e '.body.user == "typed-user-7"' <<<"$seen"
  check "the journal names the customer of the header, which wins over the user of the body" \
    wait_for 180 "journal row of customer-2" count_at_least 1 "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE end_user = 'customer-2'"
  check "the journal still names the user of a call whose user the upstream did not get" \
    wait_for 180 "journal row of typed-user-3" count_at_least 1 "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE end_user = 'typed-user-3'"
}

# --- clés : laissées telles quelles, modifiées, renouvelées, supprimées ----------------------------------------------

scenario_keys_lifecycle() {
  check "an upgrade with nothing to change leaves the keys alone" helm_up helm-upgrade-same.log
  job_log "$FULLNAME-keys" "$OUT/keys-job-same.log" || true
  check "the Job reports the two keys unchanged" file_has "$OUT/keys-job-same.log" \
    "done: 0 created, 0 updated, 0 rotated, 2 unchanged, 0 deleted"

  cat >"$WORKDIR/values-service.yaml" <<EOF
keys:
  apps:
    - name: assistant
      service: twake-assistant-renamed
      existingSecret: app-assistant
    - name: mail
      service: twake-mail
      existingSecret: app-mail
      models: [stub-chat, gpt-4o]
EOF
  check "changing the service and the models of an app updates its key" helm_up helm-upgrade-service.log -f "$WORKDIR/values-service.yaml"
  job_log "$FULLNAME-keys" "$OUT/keys-job-service.log" || true
  check "the Job reports two keys updated, none created" file_has "$OUT/keys-job-service.log" \
    "done: 0 created, 2 updated, 0 rotated, 0 unchanged, 0 deleted"
  check "the updated key keeps its value (200)" status_is "200" --bearer "$KEY_ASSISTANT" "$GATEWAY/v1/models"
  check "the key now allowed to call gpt-4o does (200)" status_is "200" \
    --bearer "$KEY_MAIL" -d '{"model":"gpt-4o","messages":[{"role":"user","content":"hi"}]}' "$GATEWAY/v1/chat/completions"
  # Ce que le journal contient des métadonnées de la clé n'est pas décidé par le chart :
  # on le regarde, et on le consigne.
  sleep 8 # les passerelles gardent une clé en cache 5 secondes (user_api_key_cache_ttl)
  chat "$KEY_ASSISTANT" stub-chat ',"user":"typed-user-5"' >/dev/null || true
  wait_for 180 "the journal row of typed-user-5" count_at_least 1 \
    "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE end_user = 'typed-user-5'" >/dev/null || true
  observe "journal row of a call made with a key whose service was renamed to twake-assistant-renamed" \
    sql "SELECT metadata::text FROM \"LiteLLM_SpendLogs\" WHERE end_user = 'typed-user-5' ORDER BY \"startTime\" DESC LIMIT 1"

  local old=$KEY_MAIL
  KEY_MAIL=sk-mail-rotated-$(openssl rand -hex 16)
  k create secret generic app-mail --from-literal=key="$KEY_MAIL" --dry-run=client -o yaml | k apply -f - >/dev/null
  check "a new value in the Secret of an app rotates its key" helm_up helm-upgrade-rotate.log -f "$WORKDIR/values-service.yaml"
  job_log "$FULLNAME-keys" "$OUT/keys-job-rotate.log" || true
  check "the Job reports the rotation" file_has "$OUT/keys-job-rotate.log" "rotated mail"
  check "the old value no longer works (401)" status_is "401" --bearer "$old" "$GATEWAY/v1/models"
  check "the new value works (200)" status_is "200" --bearer "$KEY_MAIL" "$GATEWAY/v1/models"
}

scenario_prune() {
  cat >"$WORKDIR/values-one-app.yaml" <<EOF
keys:
  apps:
    - name: assistant
      service: twake-assistant
      existingSecret: app-assistant
EOF
  check "removing an app from the values deletes its key" helm_up helm-upgrade-prune.log -f "$WORKDIR/values-one-app.yaml"
  job_log "$FULLNAME-keys" "$OUT/keys-job-prune.log" || true
  check "the Job reports the key of mail deleted, and the one of assistant updated back to its first service" \
    file_has "$OUT/keys-job-prune.log" "done: 0 created, 1 updated, 0 rotated, 0 unchanged, 1 deleted"
  check "the Job names the key it deleted" file_has "$OUT/keys-job-prune.log" "deleted mail"
  check "the deleted key is refused (401)" status_is "401" --bearer "$KEY_MAIL" "$GATEWAY/v1/models"
  check "the other key works (200)" status_is "200" --bearer "$KEY_ASSISTANT" "$GATEWAY/v1/models"
}

# --- 2. un réplica tué -----------------------------------------------------------------------------------------------

kill_under_load() { # kill_under_load NOM "options kubectl delete" : charge de 70 s, un réplica supprimé après 20 s
  local name=$1 flags=$2 victim result
  victim=$(gateway_pods | sed -n 1p)
  log "load for 70 s, and the replica $victim deleted after 20 s ($name: ${flags:-no flag})"
  k exec client -- python /scripts/loadgen.py "$GATEWAY/v1/chat/completions" "$KEY_ASSISTANT" 70 8 --slow \
    >"$OUT/loadgen-$name.log" 2>&1 &
  local load_pid=$!
  sleep 20
  # shellcheck disable=SC2086
  k delete pod "$victim" $flags --wait=false >>"$OUT/run.log" 2>&1
  wait "$load_pid" || true
  result=$(grep '^RESULT ' "$OUT/loadgen-$name.log" | sed 's/^RESULT //')
  echo "$result" >"$OUT/loadgen-$name.json"
  log "$name: $result"
  jq -e '.total > 0 and .ok > 0' <<<"$result"
}

rollout_is_done() { k rollout status "deploy/$FULLNAME" --timeout=1200s && ready_replicas_are 2; }

no_gap() { jq -e '.longest_seconds_without_success == 0' "$OUT/loadgen-$1.json"; }
no_failure() { jq -e '.failed == 0' "$OUT/loadgen-$1.json"; }
# Le hook preStop lance le `sleep` de l'image : l'image doit l'avoir, et le kubelet émet un événement quand
# un hook échoue.
prestop_can_run() {
  local pod
  pod=$(gateway_pods | sed -n 1p)
  k exec "$pod" -- sleep 0 || { echo "the image has no sleep"; return 1; }
  ! k get events --field-selector reason=FailedPreStopHook -o name | grep -q .
}

scenario_kill() {
  check "calls are answered while a replica is deleted gracefully" kill_under_load graceful ""
  check "the image has sleep, and no preStop hook failed" prestop_can_run
  check "the two replicas are ready again" wait_for 1200 "two ready replicas" rollout_is_done
  check "calls are answered while a replica is killed without a grace period" kill_under_load forced "--grace-period=0 --force"
  check "the two replicas are ready again after the kill" wait_for 1200 "two ready replicas" rollout_is_done
  check "graceful: no second went by without a call answered" no_gap graceful
  check "forced kill: no second went by without a call answered" no_gap forced
  check "graceful: not one call was lost" no_failure graceful
}

# --- 3. la rétention -------------------------------------------------------------------------------------------------

logs_have() { # logs_have MOTIF FICHIER : les logs des réplicas, gardés dans FICHIER, ont une ligne qui correspond
  local pod
  : >"$2"
  for pod in $(gateway_pods); do
    k logs "$pod" >>"$2" 2>&1 || true
  done
  grep -q -e "$1" "$2"
}

scenario_retention() {
  k get configmap "$FULLNAME-config" -o jsonpath='{.data.config\.yaml}' >"$OUT/config-deployed.yaml"
  check "the deployed config keeps the journal 30 days" file_has "$OUT/config-deployed.yaml" "maximum_spend_logs_retention_period: 30d"
  check "the deployed config schedules LiteLLM's cleanup every night at 03:00" \
    file_has "$OUT/config-deployed.yaml" "maximum_spend_logs_cleanup_cron: 0 3 \* \* \*"
  check "LiteLLM scheduled the cleanup with that cron (its own log line)" \
    logs_have "Spend log cleanup scheduled with cron: 0 3 \* \* \*" "$OUT/log-cleanup-scheduled.txt"

  # Le nettoyage, lancé chaque minute : des lignes vieilles de 31 et de 29 jours.
  check "the gateway restarts with the cleanup every minute" \
    helm_up helm-upgrade-cron.log -f "$WORKDIR/values-one-app.yaml" --set-string retention.journal.cron="* * * * *"
  must "two rows in the journal, 31 and 29 days old" sql "INSERT INTO \"LiteLLM_SpendLogs\" (request_id, call_type, \"startTime\", \"endTime\", end_user) VALUES
       ('retention-31-days', 'acompletion', now() - interval '31 days', now() - interval '31 days', 'retention-user'),
       ('retention-29-days', 'acompletion', now() - interval '29 days', now() - interval '29 days', 'retention-user')"
  check "LiteLLM's cleanup deletes the journal row 31 days old" \
    wait_for 400 "the 31-day-old row to go" count_is 0 "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE request_id = 'retention-31-days'"
  check "it keeps the journal row 29 days old" count_is 1 "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE request_id = 'retention-29-days'"
  logs_have "Removing logs older than" "$OUT/log-cleanup-run.txt" || true
  observe "what each replica logged of the cleanup of the journal (the chart gives LiteLLM no Redis: both run it)" \
    cleanup_log_lines
}

cleanup_log_lines() {
  local pod
  for pod in $(gateway_pods); do
    echo "--- $pod"
    kq logs "$pod" | grep -i -e "spend log cleanup" -e "Removing logs older" -e "Deleted .* logs" -e "cleanup" | tail -12 || true
  done
}

purge_data() {
  sql "
  INSERT INTO \"LiteLLM_DailyEndUserSpend\" (id, end_user_id, date, api_key, model, updated_at) VALUES
    ('p-1', 'purge-active',  to_char((now() AT TIME ZONE 'UTC')::date - 29, 'YYYY-MM-DD'), 'k', 'm', now()),
    ('p-2', 'purge-old',     to_char((now() AT TIME ZONE 'UTC')::date - 30, 'YYYY-MM-DD'), 'k', 'm', now()),
    ('p-3', 'purge-old',     to_char((now() AT TIME ZONE 'UTC')::date - 45, 'YYYY-MM-DD'), 'k', 'm', now()),
    ('p-4', 'purge-aliased', to_char((now() AT TIME ZONE 'UTC')::date - 40, 'YYYY-MM-DD'), 'k', 'm', now());
  INSERT INTO \"LiteLLM_EndUserTable\" (user_id, alias, spend, blocked) VALUES
    ('purge-active', NULL, 1, false),
    ('purge-old', NULL, 1, false),
    ('purge-aliased', 'a name an administrator gave', 1, false),
    ('purge-blocked', NULL, 1, true);"
}

purge_ran() {
  k delete job manual-purge --ignore-not-found >/dev/null
  k create job manual-purge --from="cronjob/$FULLNAME-purge" >/dev/null
  k wait --for=condition=complete job/manual-purge --timeout=300s
  k logs job/manual-purge | tee "$OUT/log-purge.txt"
}

scenario_purge() {
  must "rows in the daily table per end user and in the end user table, around the 30th day" purge_data
  check "the purge Job runs to its end" purge_ran
  check "it keeps the day 29 days old, the last of the 30 kept" count_is 1 "SELECT count(*) FROM \"LiteLLM_DailyEndUserSpend\" WHERE id = 'p-1'"
  check "it deletes the days 30 and 45 days old" count_is 0 "SELECT count(*) FROM \"LiteLLM_DailyEndUserSpend\" WHERE id IN ('p-2','p-3')"
  check "it deletes the end user left with no row" count_is 0 "SELECT count(*) FROM \"LiteLLM_EndUserTable\" WHERE user_id = 'purge-old'"
  check "it keeps the end user that still has a row, and the one an administrator blocked" count_is 2 \
    "SELECT count(*) FROM \"LiteLLM_EndUserTable\" WHERE user_id IN ('purge-active','purge-blocked')"
  check "it deletes the old day of an end user an administrator named, and keeps that end user" count_is 1 \
    "SELECT (SELECT count(*) FROM \"LiteLLM_DailyEndUserSpend\" WHERE id = 'p-4') + (SELECT count(*) FROM \"LiteLLM_EndUserTable\" WHERE user_id = 'purge-aliased')"
  check "it keeps what the gateway wrote today" count_at_least 1 "SELECT count(*) FROM \"LiteLLM_DailyEndUserSpend\" WHERE end_user_id = 'typed-user-1'"
}

# --- ce qu'un déploiement ne peut pas faire des en-têtes du client --------------------------------------------------

scenario_upstream_overrides() {
  cat >"$WORKDIR/values-forwarding.yaml" <<EOF
litellm:
  litellmSettings:
    add_user_information_to_llm_headers: true
    model_group_settings:
      forward_client_headers_to_llm_api: ["*"]
  generalSettings:
    forward_client_headers_to_llm_api: true
keys:
  apps:
    - name: assistant
      service: twake-assistant
      existingSecret: app-assistant
EOF
  check "the gateway restarts with a deployment that asks for the forwarding of client headers" \
    helm_up helm-upgrade-forwarding.log -f "$WORKDIR/values-forwarding.yaml"
  local seen
  seen=$(upstream_call stub-chat typed-user-6 "x-litellm-customer-id: customer-6" "x-twake-service-detail: detail-6" \
    "x-twake-initiator: initiator-6") || true
  echo "$seen" >"$OUT/upstream-forwarding-stub-chat.json"
  check "the chart keeps the client headers away from the upstream, whatever the deployment asks" \
    jq -e '.headers | (has("x-litellm-customer-id") or has("x-twake-service-detail") or has("x-twake-initiator")) | not' <<<"$seen"
  check "and no x-litellm-user_api_key_* header either, which add_user_information_to_llm_headers would add to forwarded ones" \
    jq -e '[.headers | keys[] | select(startswith("x-litellm-user_api_key"))] | length == 0' <<<"$seen"
  check "the journal still names the customer of the header" \
    wait_for 180 "journal row of customer-6" count_at_least 1 "SELECT count(*) FROM \"LiteLLM_SpendLogs\" WHERE end_user = 'customer-6'"
}

# --- la fin ----------------------------------------------------------------------------------------------------------

summary() {
  {
    echo "cluster:  $CLUSTER"
    echo "chart:    $(helm show chart "$CHART" | awk '/^(name|version|appVersion):/' | tr '\n' ' ')"
    echo "images:   $LITELLM_REF $POSTGRES_REF"
    echo "checks:   $passed passed, $failed failed"
    local f
    for f in "$OUT"/loadgen-*.json; do
      [[ -f $f ]] && echo "$(basename "$f"): $(cat "$f")"
    done
  } | tee "$OUT/SUMMARY.txt" >&2
}

main() {
  preflight
  make_cluster
  must "the test environment (Postgres, the stub model, a client pod)" prepare_cluster
  local scenario
  for scenario in "${SCENARIOS[@]}"; do
    "scenario_$scenario"
    [[ $scenario != "${UNTIL:-}" ]] || break
  done
  summary
  ((failed == 0))
}

main "$@"
