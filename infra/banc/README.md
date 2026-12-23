# Banc des modules de la passerelle

Les modules de la passerelle (la garde, [`../litellm/garde.py`](../litellm/garde.py), et ceux qui s'y ajouteront) tournent
dans LiteLLM. Le banc fait tourner la passerelle comme en production, face à des voisins factices, et joue des tests qui
l'appellent comme une application : ils envoient une requête et lisent la réponse, sans regarder à l'intérieur de LiteLLM.

| Service | Ce que c'est |
|---|---|
| `litellm` | L'image de LiteLLM de la production (`LITELLM_IMAGE` de [`../.env.example`](../.env.example)), avec [`../litellm`](../litellm) monté tel quel : `config.yaml`, `garde.py`, `jev.py`. La passerelle sous test |
| `postgres` | PostgreSQL, comme en production (`POSTGRES_IMAGE` de `../.env.example`) : LiteLLM y garde ses modèles et ses clés. Vide à chaque pile |
| `rabbitmq` | RabbitMQ officiel, avec son API de gestion. Les modules y publieront ; les tests y liront |
| `banc` | Une image de LiteLLM qui attend : on y joue les tests (Python de la passerelle, bibliothèque standard seule). Ils y lancent le **faux modèle** (`:9001`) et le **faux service de quotas** (`:9002`) que la passerelle appelle |

Les modèles du banc (`banc-conversation`, `banc-sortie-plafonnee`, `banc-embeddings`, `banc-transcription`) sont déclarés dans
la passerelle par son API d'administration, comme ceux de la production, vers le faux modèle. Aucune clé de fournisseur n'est
nécessaire.

## Lancer le banc

Docker avec Compose suffit. Depuis ce dossier :

```bash
./banc.sh                                    # monte la pile, joue tous les tests, la démonte
./banc.sh monter                             # monte la pile et la laisse en place
./banc.sh tester                             # joue tous les tests contre la pile en place
./banc.sh tester tests.test_garde            # ou seulement un module, une classe, un test :
./banc.sh tester tests.test_garde.TestGardeAudio.test_un_fichier_dont_la_duree_est_lisible_passe
./banc.sh journaux                           # journaux de tous les services
./banc.sh demonter                           # démonte la pile et ses données
```

`./banc.sh` sort en erreur si un test échoue (et affiche alors les journaux des services). La CI joue `monter` et `tester` à
chaque pull request et sur `main` (job « Banc des modules de la passerelle » de
[`verifications.yml`](../../.github/workflows/verifications.yml)).

Le premier démarrage de LiteLLM applique toutes ses migrations à une base vide : il prend du temps, d'autant plus sur un poste
chargé. `monter` attend que la passerelle réponde ; la pile, une fois montée, sert à rejouer les tests aussi souvent qu'on veut.

Le dossier du banc est monté dans le conteneur `banc` : une modification d'un test ou d'un outil se joue aussitôt, sans
remonter la pile. Une modification de `../litellm` (un module, la configuration) demande de redémarrer la passerelle :
`docker compose --env-file ../.env.example restart litellm` ; les tests attendent qu'elle réponde.

## Ce que le banc reproduit, et ce qu'il change

Identique à la production : l'image de LiteLLM (tag et empreinte lus dans `../.env.example`, donc une mise à jour de LiteLLM
change aussi le banc), le dossier de configuration monté en lecture seule sur `/app/passerelle`, la configuration
`config.yaml` (garde comprise), la commande à `--num_workers` près, `STORE_MODEL_IN_DB` et `SERVER_ROOT_PATH=/admin`, la base
PostgreSQL. Les tests appellent avec une clé d'application limitée aux modèles du banc, comme celles de la production : LiteLLM
contrôle donc les modèles que la requête nomme (replis compris) avant la garde.

Différent, et pourquoi :

- un seul processus de LiteLLM (la production en lance deux, `--num_workers 2`) : l'appel qui déclare un modèle
  (`/model/new`) met à jour le routeur du processus qui le reçoit, et les autres le lisent en base à intervalle régulier
  (`add_deployment` et `add_deployment_job` dans `proxy_server.py` de LiteLLM 1.102.1, lus, non observés) : avec deux
  processus, la requête suivante pourrait tomber sur un qui ne connaît pas encore le modèle ;
- la table des prix des modèles intégrée à l'image (`LITELLM_LOCAL_MODEL_COST_MAP`), sans la télécharger : le banc ne dépend
  pas d'Internet ;
- Caddy n'est pas dans le chemin : les tests parlent à LiteLLM directement, sous `/admin`. Ce que Caddy refuse ou limite (taille
  des fichiers audio, routes d'administration) ne se teste pas ici ;
- les modèles sont déclarés par une route `openai/` vers le faux modèle, comme ceux d'OpenRouter en production, sauf
  `banc-sortie-plafonnee`, par la route `scaleway/`, comme les modèles de conversation de Scaleway ; la route `hosted_vllm/`
  de leur modèle d'embeddings ne se teste pas ici.

## Ce que les tests couvrent

| Fichier | Ce qu'il vérifie |
|---|---|
| [`tests/test_requetes.py`](tests/test_requetes.py) | Chaque sorte de requête (conversation, conversation en flux, embeddings, transcription) traverse la passerelle jusqu'au faux modèle, et sa réponse revient ; la passerelle appelle le modèle avec sa propre clé |
| [`tests/test_garde.py`](tests/test_garde.py) | Les refus de la garde : un paramètre qui changerait de modèle ou de fournisseur, et un fichier audio dont la durée est illisible. La requête refusée ne part pas au modèle, et le message d'erreur est le texte du refus. Le plafond de sortie : une requête qui demande plus que la sortie maximale du modèle y est ramenée, par les trois API de conversation |
| [`tests/test_voisins.py`](tests/test_voisins.py) | Les outils du banc : le faux service de quotas répond et note ses appels, un voisin arrêté revient au test suivant, une consigne mal orthographiée est refusée, le courtier rend les messages publiés |

## Ajouter les tests d'un module

Un module de la passerelle se déclare dans [`../litellm/config.yaml`](../litellm/config.yaml) (`litellm_settings.callbacks`)
et se teste ici, par la passerelle, comme la garde. Les tests d'un module tiennent dans un fichier `tests/test_<module>.py` :

```python
from support.banc import CasBanc


class TestMonModule(CasBanc):
    def test_ce_que_l_appelant_voit(self):
        self.modele.programmer_conversation(texte="Bonjour", jetons_entree=12, jetons_sortie=4)

        reponse = self.conversation()

        self.assertEqual(reponse.statut, 200, reponse.texte)
```

`CasBanc` met le banc en place une fois pour tous les tests et remet les voisins factices à zéro avant chaque test. Elle donne :

| Attribut | À quoi il sert |
|---|---|
| `self.passerelle` | Le client de la passerelle : `appeler(méthode, chemin, corps, cle=…, en_tetes=…)` rend une `Reponse` (`statut`, `en_tetes`, `json()`, `texte`, `message_erreur()`, `evenements()` pour un flux SSE) ; `administrer(…)` appelle avec la clé maître. La clé par défaut est celle d'une application, limitée aux modèles du banc |
| `self.conversation(**corps)`, `self.transcrire(nom, type_contenu, octets, **champs)` | Les requêtes de conversation et de transcription les plus courantes, avec la clé de test : `corps` et `champs` ajoutent ou remplacent des champs |
| `self.modele` | Le faux modèle : `programmer_conversation(texte=…, jetons_entree=…, jetons_sortie=…)`, `programmer_embeddings(vecteurs=…, jetons_entree=…)`, `programmer_transcription(texte=…, duree=…)` disent ce qu'il répond (un nom inconnu est refusé : `TypeError`) ; `appels` liste ce qu'il a reçu (chemin, en-têtes, corps ou fichier). Un test qui attend un refus de la passerelle vérifie que `appels` est vide |
| `self.quotas` | Le faux service de quotas : il répond 200 et un objet vide à tout appel, et garde les appels reçus dans `appels`. `arreter()` ferme son port, comme un service tombé ; il écoute de nouveau au test suivant. Le module d'admission lui donnera ses réponses |
| `self.courtier` | Le RabbitMQ : `declarer_file(file, echange)` lie une file à l'échange, `lire(file)` rend les messages qui y sont arrivés, `publier(…)` en dépose un |
| `self.banc` | Le banc lui-même, pour créer une clé d'application (voir plus bas) |

Pour brancher un module aux voisins du banc :

- **Les adresses** des voisins, vues de la passerelle, sont `http://banc:9001` (faux modèle), `http://banc:9002` (faux service
  de quotas) et `rabbitmq:5672` (AMQP, identifiants `banc` / `banc`). Les ajouter en variables d'environnement du service
  `litellm` de [`docker-compose.yml`](docker-compose.yml) quand le module les lit.
- **Une dépendance de plus** dans l'image de LiteLLM (un client AMQP, par exemple) n'y est pas : l'image de la production n'a ni
  `pika`, ni `aio-pika`. Le module qui en a besoin la fait construire pour la production comme pour le banc.
- **Une clé d'application** avec ses métadonnées : `self.banc.creer_cle("sk-banc-une-autre-cle", "autre", metadata={…})` rend
  la clé, à passer à `self.passerelle.appeler(…, cle=…)`. LiteLLM exige d'une clé choisie qu'elle commence par `sk-` et compte
  au moins seize caractères.
- **Un modèle de plus** : l'ajouter à `MODELES` dans `support/banc.py` ; le banc le déclare au démarrage.
- **Un voisin de plus** : une sous-classe de `ServeurFactice` (`support/faux.py`) écrit `traiter(appel)`, comme
  `FauxServiceQuotas` ; `Banc` (`support/banc.py`) lui donne un port, l'instancie, le réinitialise et le démarre, et `CasBanc`
  l'expose.

## Mettre à jour LiteLLM

Changer `LITELLM_IMAGE` dans `../.env.example` (et `portal/dev/docker-compose.yml`, qui l'épingle aussi) change l'image du
banc : la pull request joue le banc contre la nouvelle version. Un test qui échoue dit ce qui a changé dans LiteLLM.
