# twake-gateway

Une release de ce chart est une **passerelle Twake** : [LiteLLM](https://github.com/BerriAI/litellm) (édition
communautaire) avec la garde et les modules de fournisseur de ce dépôt (`infra/litellm/garde.py`, `jev.py`), exécuté
comme le fait `infra/docker-compose.yml`, mais sur Kubernetes : au moins deux réplicas derrière un budget de
perturbation, des modèles et des comptes de fournisseurs pris dans les valeurs et dans des Secrets, une clé par
application enregistrée par un Job, et un journal qui garde 30 jours.

| Objet | Ce que c'est |
| --- | --- |
| Deployment, Service, PodDisruptionBudget, ServiceAccount | la passerelle : `replicaCount` (2 ou plus) réplicas de LiteLLM sur le port 4000 |
| ConfigMap `<release>-config` | `config.yaml` (généré à partir des valeurs) et les deux modules, montés dans `/app/passerelle` |
| Job `<release>-migrate` (hook Helm) | crée ou migre les tables avant le démarrage des réplicas (voir [Migrations de la base](#migrations-de-la-base)) |
| CronJob `<release>-purge` et sa ConfigMap | supprime les lignes journalières par utilisateur final au-delà de la rétention (voir [Rétention](#rétention)) |
| Job `<release>-keys` (hook Helm) et sa ConfigMap | enregistre la clé de chaque application dans LiteLLM après chaque installation et chaque mise à jour (voir [Clés](#clés-des-applications)) |

Les noms des Jobs et du CronJob sont tronqués, quand le nom de la release est long, à 63 et 52 caractères, ce que
Kubernetes leur permet.

Le chart ne crée **aucun Secret** ni **aucune base** : les deux relèvent du déploiement. Il expose la passerelle à
l'intérieur du cluster (`ClusterIP`) ; l'ingress, le TLS et la console d'administration n'en font pas partie.

## Prérequis

- Kubernetes 1.27 ou ultérieur, Helm 3.16 ou ultérieur (Helm 4 fonctionne aussi).
- Une base PostgreSQL pour la passerelle et un rôle qui peut y créer des tables (un Job crée ou migre les tables avant
  chaque installation et chaque mise à jour, avec le rôle qui lui est donné ; voir
  [Migrations de la base](#migrations-de-la-base)).
- Des Secrets, dans le namespace de la release : la clé maître et la clé de salage de LiteLLM, le rôle de la base, les
  comptes des fournisseurs, et la valeur de la clé de chaque application. Leurs noms sont donnés dans les valeurs.

## Installation

```bash
# La clé maître ouvre l'API d'administration : la tenir à l'écart des applications.
kubectl create secret generic gateway-auth \
  --from-literal=master-key="sk-$(openssl rand -hex 24)" \
  --from-literal=salt-key="$(openssl rand -hex 24)"
kubectl create secret generic gateway-db --from-literal=username=litellm --from-literal=password='...'
kubectl create secret generic upstream-account \
  --from-literal=api-base='https://upstream.example/v1' --from-literal=api-key='...'
kubectl create secret generic app-assistant --from-literal=key="sk-$(openssl rand -hex 24)"
```

```yaml
# values.yaml
auth:
  existingSecret: gateway-auth
database:
  host: postgres            # un Service du namespace, ou l'adresse d'une base gérée
  existingSecret: gateway-db

# Les modèles de cette passerelle : voir « Modèles » ci-dessous.
secretEnv:
  - {name: UPSTREAM_API_BASE, secretName: upstream-account, secretKey: api-base}
  - {name: UPSTREAM_API_KEY, secretName: upstream-account, secretKey: api-key}
models:
  - model_name: example-chat
    litellm_params:
      model: openai/upstream-model
      api_base: os.environ/UPSTREAM_API_BASE
      api_key: os.environ/UPSTREAM_API_KEY

# Une clé par application : voir « Clés des applications » ci-dessous.
keys:
  apps:
    - name: assistant
      service: twake-assistant
      existingSecret: app-assistant
```

```bash
helm install gateway oci://ghcr.io/linagora/charts/twake-gateway --version X.Y.Z -f values.yaml --timeout 15m
```

Le fichier `values.yaml` du chart documente chaque réglage. Trois sont obligatoires (`auth.existingSecret`,
`database.host`, `database.existingSecret`) : `values.schema.json` refuse une installation sans eux, ainsi qu'un
`replicaCount` inférieur à 2.

Helm attend les deux Jobs du chart, la migration avant les réplicas et les clés après eux, pendant `--timeout` au plus :
5 minutes s'il n'est pas donné (`helm install --help`). Une première installation tire l'image et migre une base vide,
ce qui peut prendre plus de temps : donner un délai plus grand, comme ci-dessus.

Les Jobs sont des hooks Helm. Rendus avec `helm template` et appliqués par un autre outil qui n'exécute pas les hooks
dans l'ordre, ils seraient appliqués avec les autres objets, et les réplicas pourraient démarrer avant la fin de la
migration (pas essayé) : mettre alors `migration.enabled: false`, et chaque réplica migre de lui-même.

## Modèles

`models` est la `model_list` de LiteLLM. Un modèle qui atteint un **amont compatible avec OpenAI**, une autre passerelle
LiteLLM comprise, s'écrit `openai/<nom que connaît l'amont>` avec une `api_base`. Donner la base et la clé sous la forme
`os.environ/NAME` et définir `NAME` à partir d'un Secret avec `secretEnv`, pour qu'aucune des deux ne soit dans git
(l'exemple ci-dessus). Les réglages simples, sans secret, vont dans `env`.

Les modèles sont dans git, les mêmes sur chaque réplica. Avec `litellm.storeModelInDb: true`, l'API et l'UI
d'administration peuvent aussi ajouter des modèles à la base, comme le fait `infra/docker-compose.yml` ; les réplicas
les lisent alors dans la base.

## Clés des applications

LiteLLM garde ses clés dans sa base, et son API de gestion les crée : un **Job de hook Helm** (`post-install`,
`post-upgrade`) enregistre les clés listées dans `keys.apps`, une fois que la passerelle répond. Chaque clé :

- a la **valeur que l'on met dans son Secret** (elle commence par `sk-` et compte au moins 16 caractères en tout,
  préfixe compris), pour que l'application et la passerelle lisent le même Secret et que personne ne copie une clé à la
  main (une application d'un autre namespace a besoin d'une copie du Secret) ;
- est nommée par `name` (son alias dans LiteLLM), et porte `metadata.service` (`service`), qu'aucune application ne peut
  choisir, et `metadata.managed_by` (`twake-gateway:<release>`), qui distingue les clés du chart des autres ;
- est de type `llm_api` : elle appelle les routes des modèles (`/v1/...`) et les quelques routes de lecture que LiteLLM
  regroupe avec elles (`/model/info`, `/model_group/info`, la découverte des serveurs MCP, le registre des agents), et
  rien de ce qui gère les clés, les utilisateurs ou les équipes : une route hors de la liste est refusée
  (`litellm/proxy/_types.py`, `llm_api_routes`, lignes 591 à 602 ; `litellm/proxy/auth/route_checks.py`,
  lignes 105 à 193) ;
- peut être restreinte à `models` (vide : tous les modèles).

Le Job est idempotent. Il liste les clés, planifie tout, puis modifie ce qui diffère :

| Situation | Résultat |
| --- | --- |
| Aucune clé de cet alias | créée |
| Même alias, même valeur, et mêmes service, modèles et routes, sur une clé que le chart a marquée | `unchanged` |
| Même alias et même valeur, mais un autre service, d'autres modèles ou d'autres routes, ou une clé que le chart n'a pas marquée | mise à jour sur place, la valeur conservée, et marquée comme celle du chart : une clé créée à la main avec la valeur du Secret est reprise ainsi |
| Même alias, une nouvelle valeur dans le Secret, sur une clé que le chart a marquée | renouvelée : l'ancienne clé est supprimée, une nouvelle est créée avec la nouvelle valeur |
| Une clé que le chart a marquée, pour une application qui n'est plus dans `keys.apps` | supprimée, quand `keys.prune` est vrai (il l'est par défaut) |
| Une clé créée autrement, avec l'alias d'une application mais une autre valeur | rien n'est modifié, et le Job échoue |
| Toute autre clé, créée autrement | jamais touchée |

Le Job se termine en appelant `/v1/models` avec chaque clé. Son **journal est le rapport**
(`kubectl logs job/<release>-keys`) ; quand il échoue, `helm install` ou `helm upgrade` échoue avec lui. Il attend la
passerelle pendant `keys.waitSeconds`, et Helm lui-même attend le hook 5 minutes, sauf indication contraire de
`--timeout` : relever les deux pour un premier démarrage lent. Aucun Job ne s'exécute tant que `keys.apps` est vide ;
pour retirer la dernière clé, la supprimer avec l'API d'administration.

## Rétention

`retention.days` (30) fixe à la fois ce que garde le journal et ce que gardent les tables journalières par utilisateur
final.

**Le journal** (`LiteLLM_SpendLogs`, l'enregistrement requête par requête) est purgé par LiteLLM lui-même :
`general_settings.maximum_spend_logs_retention_period: "30d"` et `maximum_spend_logs_cleanup_cron`
(`retention.journal.cron`, tous les jours à 03:00 par défaut, dans le fuseau horaire du pod). Dans LiteLLM v1.102.1,
l'ordonnanceur est dans `litellm/proxy/proxy_server.py` (lignes 10009 à 10049, la branche cron aux lignes 10016 à 10033)
et la suppression dans `litellm/proxy/db/db_transaction_queue/spend_log_cleanup.py`, qui retire les lignes dont l'heure
est antérieure à `now(UTC) - retention` (ligne 518), par lots de `DELETE ... WHERE key IN (SELECT key ... LIMIT n)`
(lignes 325 à 331). Il prend un verrou dans Redis pour qu'un seul pod l'exécute, quand il y a un Redis (lignes 586 à
630) ; le chart n'en donne aucun à LiteLLM, donc chaque réplica l'exécute (observé sur un poste de travail avec deux
réplicas : les deux écrivent « Cleanup job triggered » à chaque passage). LiteLLM n'écrit ces lignes, ni celle qui
annonce la planification (« Spend log cleanup scheduled with cron », `proxy_server.py` ligne 10031), qu'au niveau
INFO du journal du proxy. Le proxy ne le règle que pour `--debug`, `--detailed_debug` ou la variable `LITELLM_LOG`
(`proxy_server.py`, `initialize`, lignes 8376 à 8430) ; le chart ne passe aucun de ces deux arguments, donc il faut
`env.LITELLM_LOG: INFO` pour voir ces lignes. La recette kind le règle : sans lui, son contrôle de la ligne de
planification échouait sur un poste de travail.

**La table journalière par utilisateur final** (`LiteLLM_DailyEndUserSpend` : une ligne par utilisateur final, clé,
modèle, fournisseur, endpoint et jour, ce qui est la clé unique de la table dans le `schema.prisma` de LiteLLM, donc une
ligne qui nomme la personne) n'a **aucun réglage de rétention dans LiteLLM v1.102.1** : les seuls existants sont ceux du
journal, des sessions du routeur automatique et des contrôles de santé (`litellm/proxy/_types.py`, lignes 2777 à 2792).
Le chart exécute donc un **CronJob** (`retention.purge`, tous les jours à 03:30 par défaut) qui, dans une seule
transaction :

1. supprime les lignes de `LiteLLM_DailyEndUserSpend` plus anciennes que les `retention.days` derniers jours de dates
   UTC (aujourd'hui compte pour le premier : avec 30, le jour d'il y a 29 jours est conservé et celui d'il y a 30 jours
   est supprimé) ;
2. quand `retention.purge.idleEndUsers` est vrai, supprime les utilisateurs finaux de `LiteLLM_EndUserTable` que plus
   aucune ligne ne cite et que personne n'a configurés (ni alias, ni budget, ni permission, ni région, ni modèle par
   défaut, et qui ne sont pas bloqués).

Le Job utilise `psql` de l'image PostgreSQL de `retention.purge.image`, avec le rôle de base de données de la
passerelle.

## Migrations de la base

LiteLLM crée et migre ses tables au démarrage, sauf si `DISABLE_SCHEMA_UPDATE` est vrai : un réplica se contente alors
de comparer la base à son schéma, et journalise le SQL qui comblerait l'écart, s'il y en a un
(`litellm/proxy/proxy_cli.py`, lignes 1341 à 1380 ; `check_prisma_schema_diff_helper`,
`litellm/proxy/db/check_migration.py`, lignes 47 à 122 ; `should_update_prisma_schema`,
`litellm/proxy/db/prisma_client.py`, ligne 982). Le chart de LiteLLM lui-même confie les migrations à un Job et pose
cette variable sur ses réplicas, « so N replicas don't race one DB on every rollout »
(`helm/litellm-helm/templates/_helpers.tpl`, lignes 273 à 281 ; le Job est dans `migrations-job.yaml`). Ce chart fait de
même :

- un Job, `<release>-migrate`, exécute `python litellm/proxy/prisma_migration.py` depuis l'image de la passerelle, comme
  le fait le Job de migrations du chart de LiteLLM (sa ligne 50), en hook Helm `pre-install,pre-upgrade` : Helm
  l'attend, et ne crée ni ne modifie rien d'autre de la release tant qu'il n'a pas réussi. Ce script appelle
  `run_server` de LiteLLM avec `--skip_server_startup` : LiteLLM construit l'URL de connexion à partir des variables
  `DATABASE_*`, les mêmes que celles des réplicas (`litellm/proxy/proxy_cli.py`, lignes 1193 à 1195 et 1237 à 1239),
  migre la base, puis s'arrête sans démarrer le serveur. Il échoue quand la migration échoue, sauf si
  `ENFORCE_PRISMA_MIGRATION_CHECK` est faux (`litellm/proxy/prisma_migration.py`, lignes 3 à 4 et 24 à 31). Le Job n'a
  besoin de rien d'autre : ni clé maître, ni API Kubernetes, ni ServiceAccount de la release, lequel n'existe pas
  encore à la première installation. `migration.backoffLimit` et `migration.activeDeadlineSeconds` le bornent ; son
  journal (`kubectl logs job/<release>-migrate`) est le rapport ;
- les réplicas reçoivent `DISABLE_SCHEMA_UPDATE=true` et démarrent donc sur un schéma prêt ;
- `migration.enabled: false` ne génère aucun Job et laisse la variable non définie : chaque réplica migre de lui-même au
  démarrage.

Pendant une mise à jour, le Job migre la base alors que les réplicas de la version précédente servent encore : une
migration que cette version ne supporte pas les ferait échouer jusqu'à la fin du déploiement continu. Cela n'a été
vérifié pour aucune version de LiteLLM : lire ses notes de version avant de monter la version de l'image.

## Disponibilité

- Le `replicaCount` est d'au moins 2, les réplicas étant répartis sur les nœuds quand c'est possible
  (`topologySpreadConstraints`), avec un PodDisruptionBudget qui garde un réplica pendant les perturbations volontaires.
- Une mise à jour démarre un nouveau réplica avant d'en arrêter un ancien (`maxSurge: 1`, `maxUnavailable: 0`).
- Un réplica prend des appels dès que `/health/readiness` répond. Dans LiteLLM v1.102.1, cette route répond 503 tant que
  la base est inaccessible (`litellm/proxy/health_endpoints/_health_endpoints.py`, lignes 1811 à 1851), donc un réplica
  qui perd sa base sort du Service.
- Un réplica arrêté continue de servir pendant `preStopSleepSeconds` (5) : Kubernetes retire un pod en cours d'arrêt des
  endpoints du Service, et cela met un moment à atteindre chaque nœud. Puis LiteLLM reçoit le signal : uvicorn cesse
  d'accepter des connexions et attend les appels en cours, sans limite propre (LiteLLM ne lui donne jamais
  `timeout_graceful_shutdown`, et `Server.shutdown` d'uvicorn, dans `server.py` (lignes 269 à 317), attend les
  connexions sans limite par défaut : lu dans uvicorn 0.51.0, la version que contient l'image de LiteLLM v1.102.1 ;
  la recette kind consigne la version présente dans l'image). Le kubelet tue le conteneur quand
  `terminationGracePeriodSeconds` est écoulé (60, `preStopSleepSeconds` compris) : un appel plus long que ce qu'il en
  reste est coupé, donc relever ce délai jusqu'à la durée du plus long appel qu'un déploiement continu peut
  rencontrer. L'attente propre à LiteLLM, `GRACEFUL_SHUTDOWN_TIMEOUT` (30 secondes :
  `litellm/proxy/shutdown/graceful_shutdown_manager.py` ligne 32), s'exécute dans son événement d'arrêt
  (`litellm/proxy/proxy_server.py`, lignes 1371 à 1376), qu'uvicorn ne lance qu'une fois les connexions fermées.
  Observé sur un poste de travail, avec LiteLLM v1.102.1 et uvicorn 0.51.0 hors de Kubernetes : un appel en cours quand
  le processus reçoit SIGTERM reçoit sa réponse, le processus s'arrête ensuite de lui-même, et une connexion ouverte
  juste après le signal est refusée.
- Le hook `/health/drain` propre à LiteLLM, pour `preStop`, n'est pas utilisé : il est désactivé sauf si
  `general_settings.enable_drain_endpoint` est vrai, un appel à ce hook retire le pod de la rotation pour de bon, et il
  rend la main dès qu'aucun appel n'est en cours, ce qui peut arriver avant que le Service ait cessé d'en envoyer de
  nouveaux (hypothèse, pas essayé) (`litellm/proxy/health_endpoints/_health_endpoints.py`, lignes 1889 à 1935).
- Les pods des Jobs portent une étiquette `app.kubernetes.io/component` autre que celle des réplicas, pour que ni le
  Service ni le budget ne les comptent.

## Ce que l'amont reçoit de l'utilisateur final

Les applications peuvent nommer la personne derrière un appel : le champ `user` de la requête, ou l'en-tête
`x-litellm-customer-id`. LiteLLM le garde dans son journal et dans les tables par utilisateur final, que la rétention
ci-dessus couvre. Cette section traite de l'autre endroit où il pourrait aller : l'amont d'un modèle `openai/<name>` qui
a une `api_base` (une autre passerelle, par exemple), dont le propre journal garderait alors les identifiants des
personnes. **La passerelle ne les lui envoie pas** : un amont peut n'admettre que des données publiques.

Pour `user`, le chart ajoute `additional_drop_params: [user]` aux `litellm_params` de chaque modèle de `models`, chat et
embeddings compris (valeur `litellm.additionalDropParams`). Un modèle qui fixe lui-même `additional_drop_params`, même
vide, garde le sien. LiteLLM retire alors `user` quand il prépare la requête pour l'amont, après l'authentification, où
il prend la personne pour son journal et ses tables par utilisateur final (`litellm/utils.py`,
`get_end_user_id_for_cost_tracking`, lignes 9660 à 9675).

Ce qui suit est ce que fait LiteLLM v1.102.1 avec la configuration que le chart rend. Cela a été observé sur un poste de
travail, avec le proxy de cette version devant un modèle factice qui garde ce qu'il reçoit (celui de la recette kind,
`helm/tests/kind/stub-model.py`, plus deux routes, embeddings et transcription, que la recette ne rejoue pas). La
recette kind refait les appels de chat (les scénarios `upstream_*`). Le code est cité pour que la version suivante
puisse être vérifiée.

| Ce que l'application envoie | Cela atteint-il l'amont ? | Où LiteLLM en décide |
| --- | --- | --- |
| `user` dans le corps d'une chat completion ou d'une requête d'embeddings, avec la liste par défaut du chart | non : retiré, quel que soit le nom du modèle chez l'amont (observé : un nom de la liste d'OpenAI, un autre nom, un flux, des embeddings) | `additional_drop_params` passe par `_should_drop_param` (`litellm/utils.py`, ligne 3300), appelée pour chaque paramètre par `base_pre_process_non_default_params` (ligne 4036) ; le chat l'utilise par `pre_process_non_default_params` (ligne 4102, appelé ligne 4315 par `get_optional_params`), et les embeddings par `embedding_pre_process_non_default_params` (ligne 4081) |
| `user` dans le corps d'une chat completion, vers un modèle dont `additional_drop_params` n'a pas `user`, et dont le nom chez l'amont (`litellm_params.model`, après `openai/`) n'est pas dans la liste des modèles OpenAI de LiteLLM | non : retiré, que `drop_params` soit vrai ou faux | `litellm/llms/openai/chat/gpt_transformation.py`, `get_supported_openai_params` (lignes 142 à 184) n'ajoute `user` que sous la condition `if OpenAIGPTConfig.is_openai_catalog_model(model)` (ligne 180 ; la méthode, ligne 187) ; `user` fait partie des paramètres qui ne sont jamais rejetés comme non pris en charge (`litellm/utils.py`, ligne 4916) |
| `user` dans le corps d'une chat completion, vers un modèle dont `additional_drop_params` n'a pas `user`, et dont le nom chez l'amont est dans cette liste (par exemple `gpt-4o`) | oui, tel qu'envoyé | les mêmes lignes |
| `user` dans le corps d'une requête d'embeddings, vers un modèle dont `additional_drop_params` n'a pas `user`, quel que soit le nom du modèle chez l'amont | oui, tel qu'envoyé (observé avec un nom absent de la liste d'OpenAI, et `drop_params: true`) | `litellm/utils.py`, `get_optional_params_embeddings` : pour le fournisseur `openai`, les paramètres que l'appel a donnés sont gardés tels quels (`optional_params = non_default_params`, lignes 3634 à 3652), et `user` est l'un des trois paramètres d'embeddings d'OpenAI (`litellm/constants.py`, ligne 793) ; `litellm.embedding` le passe (`litellm/main.py`, lignes 6236 à 6244) et le corps envoyé à l'amont reprend ces paramètres (`litellm/llms/openai/openai.py`, ligne 1322) |
| `user` dans le formulaire d'une transcription | non, avec ou sans liste (observé). Un modèle dont `model_info.mode` est `audio_transcription` n'a pas la liste par défaut du chart : avec elle, LiteLLM ajouterait au formulaire un champ `additional_drop_params[]`, que l'amont reçoit (observé) et qu'un amont strict peut refuser. Un modèle de transcription sans ce mode a la liste, donc ce champ ; un `additional_drop_params` que le modèle fixe lui-même l'emporte, avec ou sans le mode (observé) | `user` est un paramètre de `litellm.transcription` lui-même (`litellm/main.py`, lignes 7736 à 7750) : il n'est donné qu'au journal (lignes 7805 à 7808), pas aux paramètres de la requête à l'amont (lignes 7792 à 7801) |
| les en-têtes `x-litellm-customer-id` ou `x-litellm-end-user-id` (la personne), `x-twake-service-detail` et `x-twake-initiator` (le détail du service et l'initiateur, que les contrats prévoient) | non, pour le chat, un flux, les embeddings et la transcription (observé), même quand le déploiement demande de les transmettre : le chart fixe `forward_client_headers_to_llm_api: false` et retire `model_group_settings` (observé) | `x-litellm-customer-id` et `x-litellm-end-user-id` sont lus comme l'utilisateur final, avant le `user` du corps (`litellm/constants.py`, lignes 1503 à 1508 ; `get_end_user_id_from_request_body`, `litellm/proxy/auth/auth_utils.py`, lignes 1590 à 1633). LiteLLM transmet les en-têtes du client, tous ceux qui commencent par `x-` sauf `x-stainless-*` (`litellm/proxy/litellm_pre_call_utils.py`, lignes 1271 à 1290), de deux façons : `general_settings.forward_client_headers_to_llm_api` vrai (ligne 1444), ou, pour les modèles qu'il liste, `litellm_settings.model_group_settings.forward_client_headers_to_llm_api` (lignes 1388 à 1411) |
| `metadata` dans le corps (le détail du service et l'initiateur, que les contrats prévoient aussi) | non, pour le chat, un flux et les embeddings (observé) | non lu : observé seulement |
| `safety_identifier` dans le corps | oui, tel qu'envoyé, sur le chat et sur les embeddings (observé à travers la garde) ; la garde le retirera (pull request à venir) ; `additional_drop_params: [safety_identifier]` le retire sur le chat (observé), pas sur les embeddings (observé) | parmi les paramètres que tout modèle `openai/` prend en charge (`gpt_transformation.py`, ligne 170) |
| `extra_headers` dans le corps | oui, comme en-têtes de l'appel (observé à travers la garde) | la même liste (ligne 165) |
| `extra_body` dans le corps | refusé par la garde avec une réponse 400 | `infra/litellm/garde.py` |

Ce que les réglages peuvent et ne peuvent pas faire :

- `litellm.additionalDropParams`, ou `additional_drop_params` dans les `litellm_params` d'un modèle de `models` : ce que
  LiteLLM retire de la requête vers l'amont. La liste par défaut, `[user]`, retire `user` du chat et des embeddings
  (observé). Elle ne s'applique pas à un modèle de transcription, c'est-à-dire dont `model_info.mode` est
  `audio_transcription` : `user` n'est pas transmis sur cette route de toute façon, et la liste ajouterait un champ au
  formulaire (voir la table). Un modèle de transcription qui ne déclare pas ce mode a la liste : déclarer le mode, ou
  lui donner `additional_drop_params: []`.
- Ne pas régler `litellm_settings.overwrite_user_with_key_hash`. Il remplace `user` par le sha256 de la clé de
  l'application (`litellm_pre_call_utils.py`, lignes 2071 à 2074), dans `add_litellm_data_to_request`, que la route de
  chat appelle avant les callbacks de la passerelle (`litellm/proxy/common_request_processing.py`, lignes 1842 et
  1999) : le module des relevés d'usage, qui doit lire la personne dans `user` ou dans `x-litellm-customer-id`, ne
  verrait plus qu'une clé. Le journal de LiteLLM, lui, prend la personne que l'authentification a fixée
  (`litellm/proxy/auth/user_api_key_auth.py`, ligne 604 ; `litellm_pre_call_utils.py`, ligne 1585), que ce remplacement
  ne change pas.
- Le chart ne laisse pas le déploiement transmettre les en-têtes du client : `forward_client_headers_to_llm_api` vaut
  faux, et `litellm.litellmSettings.model_group_settings`, dont c'est le seul réglage (`ModelGroupSettings`,
  `litellm/types/router.py`, ligne 972), est retiré, quoi que donnent `litellm.generalSettings` et
  `litellm.litellmSettings`, comme pour les callbacks de la garde. Les tests sont dans `tests/upstream_test.yaml`.
- `litellm_settings.add_user_information_to_llm_headers` n'agit que sur les en-têtes que LiteLLM transmet :
  `add_headers_to_llm_call` (`litellm_pre_call_utils.py`, ligne 1357) y ajoute alors l'utilisateur final, la clé et
  l'utilisateur de la clé, dans des en-têtes `x-litellm-user_api_key_*` (ligne 1367), et n'est appelée que par les deux
  transmissions ci-dessus (lignes 1408 et 1445), que le chart ferme. Observé : avec ce réglage et les deux
  transmissions demandées par le déploiement, l'amont ne reçoit aucun en-tête `x-litellm-*` ; avec la transmission
  ouverte à la main dans le fichier rendu, hors chart, il reçoit tous ceux-là et `x-twake-*`.
- `safety_identifier` : la garde (`infra/litellm/garde.py`) le retire de la requête. C'est l'objet d'une pull request à
  venir de ce dépôt ; jusqu'à elle, il part tel qu'envoyé. La liste ne suffit pas : elle le retire des requêtes de chat,
  pas des embeddings (observé). `extra_headers` : cela n'a pas été essayé avec la liste ; ce qu'elle ne couvre pas
  demanderait quelques lignes de plus dans la garde.

## Relevés d'usage

Le module des relevés d'usage (`infra/litellm/releve.py`, dans une pull request à venir de ce dépôt) publie, après
chaque appel de modèle, un relevé sur l'échange `ai-usage` d'un RabbitMQ, où le service de quotas le compte. Il ne lit
que deux variables d'environnement, que le chart pose quand `broker.enabled` est vrai (`templates/_helpers.tpl`) :

- `AI_USAGE_AMQP_URL` : l'adresse entière du courtier, `amqp://` ou `amqps://`, avec l'utilisateur et le mot de passe,
  encodés en pourcentage s'ils ont des caractères réservés. Comme elle porte le mot de passe, le chart la lit dans la
  clé `broker.urlKey` (`url` par défaut) du Secret `broker.existingSecret`, que le déploiement crée :
  `kubectl create secret generic gateway-broker --from-literal=url='amqps://<utilisateur>:<mot de passe>@<hôte>:5671/'`.
  Le module recommande `amqps://` pour un courtier hors du réseau privé du déploiement, parce que les relevés citent des
  adresses de courriel. Sans cette variable, le module est inactif et ne publie rien. Une adresse qui n'est ni `amqp://`
  ni `amqps://` avec un hôte, ou dont le port est faux, empêche LiteLLM de démarrer.
- `AI_USAGE_DEPLOYMENT` : le nom de ce déploiement de la passerelle, que le module écrit dans chaque relevé
  (`broker.deployment` ; il n'a rien à voir avec le Deployment Kubernetes). Minuscules, chiffres et tirets, 63
  caractères au plus, le premier étant une lettre ou un chiffre. Le module le valide ainsi quand l'adresse est donnée,
  et LiteLLM ne démarre pas s'il ne convient pas : le rendu du chart échoue d'abord, avec un message qui dit pourquoi.

Le nom de l'échange, `ai-usage`, est une constante du module, et le déploiement du courtier le déclare : le module ne le
déclare pas. Le TLS vient du schéma `amqps://` de l'adresse. Ni l'un ni l'autre n'est un réglage du chart, qui refuse
les réglages `broker.*` qu'il ne connaît pas.

Deux choses restent à faire avant que la passerelle publie, avec le module :

- **L'image.** Le module a besoin du client AMQP `aio-pika` et refuse de démarrer sans lui. L'image de LiteLLM, celle
  que le chart épingle par défaut, ne l'a pas : `infra/litellm/Dockerfile`, de la même pull request, l'ajoute. Avec
  `broker.enabled`, `image.*` doit donc désigner une image construite avec lui.
- **Le chargement du module.** Le chart ne charge pas encore `releve.py` : son fichier n'est pas dans
  `files/modules/`, et la liste `callbacks` de `templates/_helpers.tpl` ne cite que la garde. Cela se fait quand le
  module est fusionné ; `helm/tests/check.sh` signalera alors la différence avec `infra/litellm/config.yaml`.

## Ce que le chart laisse au déploiement

Par rapport à `infra/docker-compose.yml` : le reverse proxy (Caddy) et le préfixe `/admin` (`SERVER_ROOT_PATH`), la
connexion à la console d'administration (`UI_USERNAME`, `UI_PASSWORD`), le portail, Superset et Redis ne font pas partie
du chart, et `store_model_in_db` est désactivé par défaut. L'API d'administration répond sur le port de la passerelle, à
la clé maître : garder le Service dans le cluster, ou filtrer `/key`, `/user`, `/model` et les autres routes de gestion
devant lui. Le certificat de la base n'est pas vérifié : `database.sslMode` accepte `disable`, `prefer` ou `require`,
les modes qui n'ont besoin d'aucun fichier de CA dans les pods.

## Tests

Depuis la racine du dépôt :

```bash
helm/tests/check.sh        # lint, helm-unittest, kubeconform, les images et réglages comparés à infra/,
                           # les tests du script des clés, shellcheck : sans cluster
helm/tests/kind/run.sh     # installe le chart dans un cluster kind jetable, avec un modèle factice, et le vérifie
```

`check.sh` a besoin de Helm avec le plugin [helm-unittest](https://github.com/helm-unittest/helm-unittest) (1.0.3 pour
Helm 3, 1.3.0 pour Helm 4), de kubeconform, de shellcheck et de Python 3. `kind/run.sh` a besoin de Docker, de kind, de
kubectl, de jq, d'openssl et d'un réseau : le cluster tire les deux images que le chart épingle (550 Mo compressés), par
leurs condensats. Il crée son propre cluster, ne supprime que celui-là, et garde ses journaux et ses verdicts
(`results.txt`, `SUMMARY.txt`) sous `OUTPUT_DIR`. `UNTIL=kill` l'arrête après l'installation, les chat completions et le
réplica tué ; la liste des scénarios est en tête de `kind/run.sh`.

## Versions et publication

Ce dépôt ne publie aucune image : celle de la passerelle est celle de LiteLLM, épinglée par son condensat dans
`infra/.env.example`, et les autres sont construites sur le serveur (`docs/RUNBOOK-INSTALL.md`). Ce qu'il publie est une
version, un tag `vX.Y.Z` (`CONTRIBUTING.md`, Releases), et le chart la suit : `.github/workflows/chart.yml` le publie
sur `oci://ghcr.io/linagora/charts/twake-gateway` quand ce tag est poussé, une fois ses contrôles et la recette kind
réussis, comme le fait `linagora/twake-directory-manager` pour son chart (`.github/workflows/release.yml`, job `helm`).
Sa version et son `appVersion` sont ceux du tag, qui est la version du projet (`portal/package.json`) : `Chart.yaml`
contient `0.0.0-dev`. La première publication crée le package en privé dans l'organisation : le rendre public, et le
lier à ce dépôt, dans les réglages du package.
