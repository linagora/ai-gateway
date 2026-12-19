#!/usr/bin/env bash
# Les contrôles du chart qui ne demandent aucun cluster. La CI exécute ce script (.github/workflows/chart.yml) ;
# lancez-le avant d'ouvrir une pull request qui touche helm/, infra/litellm/ ou infra/.env.example.
#
#   helm/tests/check.sh
#
# Nécessite helm (3.16 ou plus récent, 4 compris) avec le plugin helm-unittest, kubeconform, shellcheck et python3.
# La recette kind, qui demande Docker, est helm/tests/kind/run.sh.
#
# Environnement :
#   KUBERNETES_VERSION  la version de Kubernetes contre laquelle kubeconform valide les manifestes (par défaut 1.31.0)
#   KUBECONFORM_CACHE   un dossier où kubeconform garde les schémas qu'il télécharge
#
# Le code de sortie est 0 quand tous les contrôles ont réussi.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
CHART=$REPO/helm/twake-gateway
KUBERNETES_VERSION=${KUBERNETES_VERSION:-1.31.0}
WORKDIR=$(mktemp -d)
trap 'rm -rf "$WORKDIR"' EXIT

step() { printf '\n== %s\n' "$*"; }

VALUES=("$CHART/ci/default-values.yaml" "$CHART/ci/full-values.yaml")

step "helm lint --strict, with the values of ci/"
for values in "${VALUES[@]}"; do
  helm lint --strict "$CHART" -f "$values"
done

step "helm unittest: the manifests the chart renders"
helm unittest "$CHART"

step "kubeconform: the manifests are valid for Kubernetes $KUBERNETES_VERSION"
kubeconform_args=(-strict -summary -kubernetes-version "$KUBERNETES_VERSION")
[[ -n ${KUBECONFORM_CACHE:-} ]] && kubeconform_args+=(-cache "$KUBECONFORM_CACHE")
for values in "${VALUES[@]}"; do
  helm template check "$CHART" -f "$values" | kubeconform "${kubeconform_args[@]}"
done

step "the modules and the script of the chart are the files of the repository, in the packaged chart too"
helm package "$CHART" --version 0.0.0-check --app-version 0.0.0-check --destination "$WORKDIR" >/dev/null
PACKAGE=$WORKDIR/twake-gateway-0.0.0-check.tgz
helm template check "$PACKAGE" -f "${VALUES[1]}" --show-only templates/configmap.yaml >"$WORKDIR/configmap.yaml"
helm template check "$PACKAGE" -f "${VALUES[1]}" --show-only templates/configmap-keys.yaml >"$WORKDIR/configmap-keys.yaml"
python3 -I "$HERE/embedded.py" "$WORKDIR/configmap.yaml" garde.py "$REPO/infra/litellm/garde.py"
python3 -I "$HERE/embedded.py" "$WORKDIR/configmap.yaml" jev.py "$REPO/infra/litellm/jev.py"
python3 -I "$HERE/embedded.py" "$WORKDIR/configmap-keys.yaml" provision-keys.py "$CHART/files/provision-keys.py"

step "the images of the chart are the ones of infra/.env.example (a LiteLLM or PostgreSQL upgrade changes both)"
rendered_image() { # rendered_image TEMPLATE : l'image que rend un template avec les valeurs par défaut
  helm template check "$CHART" -f "${VALUES[0]}" --show-only "templates/$1" |
    sed -n 's/^ *image: "\{0,1\}\([^" ]*\)"\{0,1\}$/\1/p' | head -1
}
pinned_in_env() { sed -n "s/^$1=//p" "$REPO/infra/.env.example"; }
same_image() { # same_image TEMPLATE VARIABLE
  local rendered pinned
  rendered=$(rendered_image "$1")
  pinned=$(pinned_in_env "$2")
  if [[ -n $rendered && $rendered == "$pinned" ]]; then
    echo "identical: $2 is $rendered"
  else
    echo "DIFFERENT: $1 renders '$rendered', infra/.env.example has $2='$pinned'"
    return 1
  fi
}
same_image deployment.yaml LITELLM_IMAGE
same_image cronjob-purge.yaml POSTGRES_IMAGE

step "infra/litellm/config.yaml still says what the configuration of the chart (_helpers.tpl) copies from it"
for setting in 'callbacks: garde.garde' '{"provider": "typesafe", "custom_handler": jev.jev}' \
  '{"provider": "vllm-sr", "custom_handler": jev.jev}' 'drop_params: true' 'store_prompts_in_spend_logs: false' \
  'user_api_key_cache_ttl: 5'; do
  if grep -qF -- "$setting" "$REPO/infra/litellm/config.yaml"; then
    echo "found: $setting"
  else
    echo "MISSING from infra/litellm/config.yaml: $setting (update templates/_helpers.tpl and tests/configmap_test.yaml)"
    exit 1
  fi
done

step "the Python tests: the key provisioning script against a fake gateway, and the stub model of the kind test"
python3 -I -m unittest discover -s "$HERE/unit" -t "$HERE/unit"

step "the Python of the kind test compiles (it only runs in the cluster)"
python3 -I -B -c 'import ast, sys
for path in sys.argv[1:]:
    ast.parse(open(path, encoding="utf-8").read(), path)
    print("syntax ok:", path)' "$HERE"/kind/*.py "$HERE/embedded.py"

step "shellcheck: the scripts of the tests"
shellcheck -x -s bash "$HERE/check.sh" "$HERE/kind/run.sh" "$HERE/kind/lib.sh"

printf '\nAll the checks passed.\n'
