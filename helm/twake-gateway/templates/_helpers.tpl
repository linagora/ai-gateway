{{/* Nom du chart, et des ressources de la release. */}}
{{- define "twake-gateway.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "twake-gateway.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Le nom d'un Job ou d'un CronJob de la release : le nom complet, tronqué pour que lui et le suffixe tiennent dans la
longueur que Kubernetes autorise (63 pour un Job, dont les pods portent son nom en étiquette ; 52 pour un CronJob, dont
les Jobs en ajoutent 11).
Prend un dict : "context" est la racine, "suffix" la partie, "limit" la longueur maximale du nom.
*/}}
{{- define "twake-gateway.jobName" -}}
{{- $tail := printf "-%s" .suffix -}}
{{- printf "%s%s" (include "twake-gateway.fullname" .context | trunc (int (sub (int .limit) (len $tail))) | trimSuffix "-") $tail -}}
{{- end }}

{{- define "twake-gateway.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Les étiquettes par lesquelles le Service, le budget de perturbation et le Deployment sélectionnent les réplicas.
Les pods des Jobs portent un autre composant, pour qu'aucun d'eux ne soit jamais compté parmi les réplicas.
*/}}
{{- define "twake-gateway.selectorLabels" -}}
app.kubernetes.io/name: {{ include "twake-gateway.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/component: gateway
{{- end }}

{{- define "twake-gateway.labels" -}}
helm.sh/chart: {{ include "twake-gateway.chart" . }}
{{ include "twake-gateway.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Les étiquettes d'une partie autre que la passerelle. Prend un dict : "context" est la racine, "component" la partie.
*/}}
{{- define "twake-gateway.componentLabels" -}}
helm.sh/chart: {{ include "twake-gateway.chart" .context }}
app.kubernetes.io/name: {{ include "twake-gateway.name" .context }}
app.kubernetes.io/instance: {{ .context.Release.Name }}
app.kubernetes.io/component: {{ .component }}
app.kubernetes.io/version: {{ .context.Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .context.Release.Service }}
{{- end }}

{{- define "twake-gateway.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "twake-gateway.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/* repository:tag, suivi de @digest quand il y en a un. Prend le dictionnaire de l'image. */}}
{{- define "twake-gateway.imageRef" -}}
{{- if .digest }}
{{- printf "%s:%s@%s" .repository .tag .digest }}
{{- else }}
{{- printf "%s:%s" .repository .tag }}
{{- end }}
{{- end }}

{{/*
config.yaml de LiteLLM. Les réglages du déploiement viennent d'abord, et ceux qui appartiennent au chart les écrasent,
notamment la clé maître, ce que le journal conserve, les callbacks, où se trouve la garde de la passerelle, et les
en-têtes du client, que la passerelle ne transmet jamais à l'amont : ils portent la personne (x-litellm-customer-id,
x-twake-initiator). LiteLLM les transmet par general_settings.forward_client_headers_to_llm_api, et pour certains
modèles par litellm_settings.model_group_settings, dont c'est le seul réglage (ModelGroupSettings). Il ajoute aussi
l'utilisateur final à ces en-têtes quand add_user_information_to_llm_headers est vrai, mais seulement quand il en
transmet (litellm/proxy/litellm_pre_call_utils.py, add_headers_to_llm_call).
*/}}
{{- define "twake-gateway.config" -}}
{{- $general := mustMergeOverwrite (deepCopy .Values.litellm.generalSettings) (dict
      "forward_client_headers_to_llm_api" false
      "master_key" "os.environ/LITELLM_MASTER_KEY"
      "store_model_in_db" .Values.litellm.storeModelInDb
      "store_prompts_in_spend_logs" false
      "maximum_spend_logs_retention_period" (printf "%dd" (int .Values.retention.days))
      "maximum_spend_logs_cleanup_cron" .Values.retention.journal.cron
      "user_api_key_cache_ttl" (int .Values.litellm.userApiKeyCacheTtl)) -}}
{{- $litellm := mustMergeOverwrite (deepCopy .Values.litellm.litellmSettings) (dict
      "callbacks" (list "garde.garde")
      "custom_provider_map" (list
        (dict "provider" "typesafe" "custom_handler" "jev.jev")
        (dict "provider" "vllm-sr" "custom_handler" "jev.jev"))) -}}
{{- $_ := unset $litellm "model_group_settings" -}}
{{- $config := dict "general_settings" $general "litellm_settings" $litellm -}}
{{- /*
  Chaque modèle reçoit la liste de litellm.additionalDropParams, sauf s'il fixe lui-même additional_drop_params : un
  modèle qui le fait, même avec une liste vide, garde la sienne. Un modèle dont le mode est la transcription audio
  (model_info.mode: audio_transcription) ne la reçoit pas : LiteLLM ne lui transmet pas user de toute façon, et il
  ajouterait la liste au formulaire de la requête (additional_drop_params[]), ce qu'un amont strict peut refuser. Les
  modèles de values ne sont pas modifiés.
*/ -}}
{{- $models := list -}}
{{- range .Values.models -}}
{{- $model := deepCopy . -}}
{{- $info := default dict $model.model_info -}}
{{- $transcription := eq (toString (default "" $info.mode)) "audio_transcription" -}}
{{- if and $.Values.litellm.additionalDropParams
      (not $transcription)
      (not (hasKey $model.litellm_params "additional_drop_params")) -}}
{{- $_ := set $model.litellm_params "additional_drop_params" (deepCopy $.Values.litellm.additionalDropParams) -}}
{{- end -}}
{{- $models = append $models $model -}}
{{- end -}}
{{- if $models }}{{ $_ := set $config "model_list" $models }}{{ end -}}
{{- if .Values.litellm.routerSettings }}{{ $_ := set $config "router_settings" .Values.litellm.routerSettings }}{{ end -}}
{{- toYaml $config -}}
{{- end }}

{{/*
L'environnement du courtier où le module des relevés d'usage publie.
Le module n'existe pas encore et sera maître de ces noms : les templates les définissent ici, et nulle part ailleurs,
pour que les renommer revienne à modifier ce bloc.
*/}}
{{- define "twake-gateway.brokerEnv" -}}
- name: AI_USAGE_AMQP_HOST
  value: {{ .Values.broker.host | quote }}
- name: AI_USAGE_AMQP_PORT
  value: {{ .Values.broker.port | toString | quote }}
- name: AI_USAGE_AMQP_VHOST
  value: {{ .Values.broker.vhost | quote }}
- name: AI_USAGE_AMQP_EXCHANGE
  value: {{ .Values.broker.exchange | quote }}
- name: AI_USAGE_AMQP_TLS
  value: {{ .Values.broker.tls | toString | quote }}
- name: AI_USAGE_AMQP_USERNAME
  valueFrom:
    secretKeyRef:
      name: {{ .Values.broker.existingSecret }}
      key: {{ .Values.broker.usernameKey }}
- name: AI_USAGE_AMQP_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.broker.existingSecret }}
      key: {{ .Values.broker.passwordKey }}
{{- end }}

{{/* L'environnement de la base, lu par LiteLLM (DATABASE_*) et par psql (PG*). */}}
{{- define "twake-gateway.databaseEnv" -}}
- name: DATABASE_HOST
  value: {{ printf "%s:%d" .Values.database.host (int .Values.database.port) | quote }}
- name: DATABASE_NAME
  value: {{ .Values.database.name | quote }}
- name: DATABASE_USERNAME
  valueFrom:
    secretKeyRef:
      name: {{ .Values.database.existingSecret }}
      key: {{ .Values.database.usernameKey }}
- name: DATABASE_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.database.existingSecret }}
      key: {{ .Values.database.passwordKey }}
{{- with .Values.database.sslMode }}
- name: DATABASE_SSLMODE
  value: {{ . | quote }}
{{- end }}
{{- end }}
