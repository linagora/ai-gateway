"""Déclare dans LiteLLM les modèles de la liste blanche OpenRouter (litellm/liste-blanche-openrouter.yaml)
et vérifie qu'aucun autre modèle OpenRouter, ni aucun joker, n'y est déclaré. Idempotent.

  cd /opt/linagora-ia && docker compose exec -T litellm python3 - [--appliquer] [--seulement=nom,nom] [--supprimer-hors-liste] < scripts/sync-openrouter.py

Sans option : affiche le plan et sort en erreur s'il reste un écart. --appliquer crée ou met à jour les
modèles de la liste ; --seulement=nom,nom limite ces créations et mises à jour aux modèles nommés (les autres
écarts restent signalés) ; --supprimer-hors-liste supprime en plus les modèles OpenRouter qui n'y figurent pas.
Un modèle de la liste qu'OpenRouter ne publie plus (404), sans point d'accès retenu (aucun dans sa zone, ou aucun sous
son plafond), ou dont OpenRouter publie un autre prix de recherche que la liste, est un écart : signalé, sa déclaration
laissée en l'état, sans arrêter le passage pour les autres modèles.

Pour chaque modèle : points d'accès OpenRouter de sa zone (API publique /models/<id>/endpoints), hors paliers de
service (flex, priority), que le routage par provider.only n'atteint pas ; prix
en € = prix le plus élevé de ces points d'accès × (1 + frais) × taux, routage limité à ces points
d'accès, avec repli de l'un à l'autre quand le premier choisi par OpenRouter est saturé ou en panne : le repli
ne sort pas de provider.only (vérifié le 2026-10-31). Jetons lus depuis le cache (et écrits) : même calcul sur les
prix de cache publiés, à défaut
le prix d'entrée ; sans prix de cache déclaré, LiteLLM les compterait à 0 €. Déclaration « openai/<id> » sur l'API d'OpenRouter, et non par la route
« openrouter/ » de LiteLLM : celle-ci enregistre le coût renvoyé par OpenRouter, en dollars, à la
place de nos tarifs en euros (vérifié sur la 1.102.1).
Alias d'OpenRouter (« ~deepseek/deepseek-flash-latest ») : sans point d'accès à eux, ils renvoient chaque requête vers le
dernier modèle d'une famille (alias_target de la liste des modèles). Points d'accès, prix et faits sont ceux de cette
cible ; la déclaration garde l'alias, qu'OpenRouter résout à chaque appel, et note la cible (openrouter_cible) : quand
OpenRouter en change, le plan signale l'écart.
Zone UE : les points d'accès régionaux (/eu de Mistral et de Google Vertex) ne figurent plus dans la liste globale
d'OpenRouter depuis le 2026-12 : ils sont lus sur https://eu.openrouter.ai/api/v1 et fusionnés avec la liste globale.
Niveau N2 (niveau: N2 dans la liste) : le routage reçoit data_collection = deny et zdr = true.
En-tête User-Agent : le domaine européen d'OpenRouter refuse l'agent par défaut de Python (HTTP 403, Cloudflare 1010).
Modèles d'images (sortie « image ») : appelés par la conversation (modalities), où LiteLLM compte les jetons
d'image au prix de sortie déclaré ; son API d'images, qui enregistre 0 €, est refusée par la garde. Prix de
sortie = prix du jeton d'image × majoration (facultative, pour un minimum facturé par image) ; prix indicatif
d'une image = ce prix × jetons_par_image, pour le catalogue du portail.
Modèles qui cherchent sur le web à chaque requête (Perplexity Sonar) : prix d'une recherche selon sa profondeur
(recherche_usd de la liste blanche), que LiteLLM ajoute à chaque réponse qui cite ses sources ; la déclaration donne
la profondeur par défaut, que la garde applique aux requêtes qui n'en demandent pas (LiteLLM compterait la moyenne).
Faits lus par le portail pour la configuration d'OpenCode : sortie maximale (le plus petit maximum des points
d'accès retenus, plafonné par la limite du modèle que publie OpenRouter, car certains points d'accès annoncent
plus qu'ils n'acceptent), efforts de raisonnement et effort par défaut (liste des modèles d'OpenRouter), contenus
acceptés en entrée et produits en sortie. Appel d'outils (appel_outils), vrai si un point d'accès retenu prend des
outils : le portail écarte des assistants de code les modèles qui n'en prennent pas.
"""
import json
import os
import sys
import urllib.error
import urllib.request

import yaml

LISTE = "/app/passerelle/liste-blanche-openrouter.yaml"
PROXY = "http://localhost:4000/admin"
OPENROUTER = "https://openrouter.ai/api/v1"
OPENROUTER_UE = "https://eu.openrouter.ai/api/v1"
SOURCE = "liste-blanche-openrouter"  # model_info.source des modèles gérés par ce script
# Éditeur d'un modèle, d'après l'auteur de son identifiant OpenRouter (à défaut, l'auteur tel quel).
EDITEURS = {"mistralai": "Mistral AI", "google": "Google", "z-ai": "Z.ai (Zhipu)", "deepseek": "DeepSeek",
            "moonshotai": "Moonshot AI", "qwen": "Alibaba (Qwen)", "black-forest-labs": "Black Forest Labs",
            "xiaomi": "Xiaomi", "nvidia": "NVIDIA", "perplexity": "Perplexity"}

appliquer = "--appliquer" in sys.argv
supprimer = "--supprimer-hors-liste" in sys.argv
seulement = next((a.split("=", 1)[1].split(",") for a in sys.argv if a.startswith("--seulement=")), None)


def agir(nom):
    """Le modèle `nom` est-il créé ou mis à jour par ce passage ?"""
    return appliquer and (seulement is None or nom in seulement)


def http(methode, url, corps=None, auth=True):
    # Le domaine européen d'OpenRouter refuse l'agent par défaut de Python (HTTP 403, Cloudflare 1010).
    entetes = {"Content-Type": "application/json", "User-Agent": "ai-gateway-sync"}
    if auth:
        entetes["Authorization"] = f"Bearer {os.environ['LITELLM_MASTER_KEY']}"
    req = urllib.request.Request(url, method=methode, headers=entetes, data=json.dumps(corps).encode() if corps is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise ErreurHTTP(methode, url, e)


class ErreurHTTP(SystemExit):
    """Refus d'une API : arrête le passage, avec son message, sauf si l'appelant traite son statut."""

    def __init__(self, methode, url, erreur):
        super().__init__(f"{methode} {url} : HTTP {erreur.code} {erreur.read()[:300]!r}")
        self.statut = erreur.code


class SansPointDAcces(Exception):
    """Modèle de la liste qu'OpenRouter ne publie plus, sans point d'accès retenu, ou sans point d'accès au prix de recherche
    de la liste : écart signalé, sans arrêter le passage."""


def fiche_openrouter(base, modele):
    """Fiche publique d'un modèle, avec ses points d'accès."""
    try:
        return http("GET", f"{base}/models/{modele}/endpoints", auth=False)["data"]
    except ErreurHTTP as e:
        if e.statut == 404:
            raise SansPointDAcces(f"{modele} absent d'OpenRouter ({base} : HTTP 404)") from None
        raise


def dans_zone(tag, zone):
    return [z for z in zone if tag == z or tag.startswith(z + "/")]


def arrondi(x):
    """Six chiffres significatifs."""
    return float(f"{x:.6g}")


def usd_par_mtoken(point, cle):
    """Prix d'un point d'accès en $ par million de jetons, arrondi : sans arrondi, 0,00000396 × 1e6 donne
    3,9600000000000004, et un point d'accès facturé au plafond de 3,96 $ en serait exclu."""
    return arrondi(float(point["pricing"][cle]) * 1e6)


# Efforts de raisonnement, du plus faible au plus fort : OpenRouter les publie dans le désordre.
ORDRE_EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]
# Modalités d'OpenRouter dans le vocabulaire du portail (« file » : documents PDF), dans un ordre fixe.
CONTENUS = {"text": "text", "image": "image", "file": "pdf", "audio": "audio", "video": "video"}


def contenus(modalites):
    """Contenus déclarés pour le portail, d'après les modalités d'OpenRouter."""
    return [c for m, c in CONTENUS.items() if m in modalites]


def declaration(entree, cfg, modeles_openrouter):
    """Déclaration LiteLLM d'un modèle de la liste blanche ; `modeles_openrouter` : liste publique d'OpenRouter, par identifiant."""
    zone = [z for z in cfg["zones"][entree["zone"]] if z not in entree.get("exclus", [])]
    # Alias (« ~… ») : points d'accès et faits de sa cible, qu'OpenRouter publie dans la liste des modèles. Sans cible
    # publiée, l'alias n'a aucun point d'accès : écart signalé.
    cible = ((modeles_openrouter.get(entree["openrouter"]) or {}).get("alias_target") or {}).get("slug")
    source = cible or entree["openrouter"]
    donnees = fiche_openrouter(OPENROUTER, source)
    if entree["zone"] == "UE":
        # Points d'accès régionaux UE (/eu de Mistral et de Google Vertex) : OpenRouter ne les publie plus dans la liste
        # globale depuis le 2026-12, seulement sur le domaine UE. Fusion par tag : un point d'accès déjà présent dans
        # la liste globale garde son entrée.
        eu = fiche_openrouter(OPENROUTER_UE, source)
        tags = {e["tag"] for e in donnees["endpoints"]}
        donnees = {**donnees, "endpoints": donnees["endpoints"] + [e for e in eu["endpoints"] if e["tag"] not in tags]}
    # Paliers de service d'OpenRouter (service_tier « flex » ou « priority ») : points d'accès à part, que provider.only
    # n'atteint pas (vérifié le 2026-11-21 : deepseek-v4-pro, réduit à deepinfra/fp8/flex, refusé « permits only:
    # deepinfra »). Ni retenus, ni comptés dans le prix.
    tous = [e for e in donnees["endpoints"] if not e.get("service_tier")]
    plafond = entree.get("prix_max_usd")
    retenus = [e for e in tous if dans_zone(e["tag"], zone) and (
        plafond is None or (usd_par_mtoken(e, "prompt") <= plafond[0] and usd_par_mtoken(e, "completion") <= plafond[1]))]
    if not retenus:
        # Des points d'accès de la zone, tous au-dessus du plafond : leurs prix disent de combien.
        if hors_plafond := [e for e in tous if dans_zone(e["tag"], zone)]:
            raise SansPointDAcces(f"plafond de {plafond[0]} $ / {plafond[1]} $ dépassé dans la zone {entree['zone']} (" + ", ".join(
                f"{e['tag']} : {usd_par_mtoken(e, 'prompt'):g} $ / {usd_par_mtoken(e, 'completion'):g} $" for e in hors_plafond) + ")")
        raise SansPointDAcces(f"aucun point d'accès OpenRouter dans la zone {entree['zone']} (disponibles : {', '.join(e['tag'] for e in tous)})")
    usd_in = max(float(e["pricing"]["prompt"]) for e in retenus)
    usd_out = max(float(e["pricing"]["completion"]) for e in retenus)
    # Modèle d'images : ses jetons de sortie sont surtout des jetons d'image, au prix le plus élevé. La majoration
    # couvre un minimum facturé par image (Black Forest Labs : un mégapixel, même pour une image plus petite).
    sorties = set((donnees.get("architecture") or {}).get("output_modalities") or [])
    image = "image" in sorties
    if image:
        usd_out = max(usd_out, max(float((e.get("pricing") or {}).get("image_output") or 0) for e in retenus))
    majoration = entree.get("majoration", 1)
    k = (1 + cfg["frais_openrouter"]) * cfg["taux_usd_eur"]
    # Repli permis entre les points d'accès retenus : sans lui, un seul point d'accès saturé, le moins cher, qu'OpenRouter
    # choisit d'abord, rendait le modèle indisponible. Le repli ne sort pas de « only » (vérifié le 2026-10-31).
    provider = {"only": sorted({z for e in retenus for z in dans_zone(e["tag"], zone)}), "allow_fallbacks": True}
    if entree["zone"] == "monde":
        provider["data_collection"] = "deny"
    if entree.get("niveau") == "N2":
        # Niveau N2 (données internes à diffusion restreinte) : fournisseur sans collecte ni conservation. La zone UE
        # limite déjà le routage à mistral/eu (api.eu.mistral.ai), dont la politique publiée par OpenRouter est sans
        # entraînement ni conservation (vérifié le 2026-12-20).
        provider["data_collection"] = "deny"
        provider["zdr"] = True
    if plafond is not None:
        provider["max_price"] = {"prompt": plafond[0], "completion": plafond[1]}
    # Tarifs qu'OpenRouter facture à part et que LiteLLM sait compter : l'audio en entrée (au jeton audio, soit à la
    # seconde pour Voxtral) et le contexte long (au-delà de 200 000 jetons). Sans eux, LiteLLM compterait l'audio au
    # prix du texte, et les budgets des clés sous-estimeraient la dépense.
    supplements = {}
    # Jetons lus depuis le cache, et écrits pour les points d'accès qui facturent l'écriture : prix le plus élevé publié
    # par les points d'accès retenus, à défaut le prix d'entrée. Sans prix déclaré, LiteLLM 1.102.1 compte les jetons lus
    # depuis le cache à 0 € (prix personnalisés), alors qu'OpenRouter les facture.
    usd_cache = {champ: max((float(p) for e in retenus if (p := (e.get("pricing") or {}).get(champ)) is not None), default=usd_in)
                 for champ in ("input_cache_read", "input_cache_write")}
    audio = max(float((e.get("pricing") or {}).get("audio") or 0) for e in retenus)
    if audio > 0:
        supplements["input_cost_per_audio_token"] = arrondi(audio * k)
    paliers = [o for e in retenus for o in (e.get("pricing") or {}).get("overrides") or [] if o.get("min_prompt_tokens") == 200_000]
    if paliers:
        supplements["input_cost_per_token_above_200k_tokens"] = arrondi(max(float(o["prompt"]) for o in paliers) * k)
        supplements["output_cost_per_token_above_200k_tokens"] = arrondi(max(float(o["completion"]) for o in paliers) * k)
    # Recherche sur le web, facturée à chaque requête selon sa profondeur (recherche_usd : Perplexity Sonar) : OpenRouter ne
    # publie que le prix de la profondeur par défaut (low), la liste blanche donne les trois. LiteLLM ajoute le prix de la
    # profondeur demandée à chaque réponse qui cite ses sources (url_citation), celui de la profondeur moyenne quand la
    # requête n'en demande aucune : la déclaration donne la profondeur par défaut, que la garde applique à la requête et au
    # calcul du coût. Le prix de recherche que publie Gemini n'est pas déclaré : web_search_options ne déclenche pas sa
    # recherche (vérifié le 2026-10-14), le greffon web (plugins) est refusé par la garde.
    if prix_recherche := entree.get("recherche_usd"):
        recherche = max(float((e.get("pricing") or {}).get("web_search") or 0) for e in retenus)
        if recherche != prix_recherche[0]:
            raise SansPointDAcces(f"recherche facturée {recherche:g} $ par OpenRouter, {prix_recherche[0]:g} $ dans recherche_usd : liste blanche à revoir")
        supplements["search_context_cost_per_query"] = {
            f"search_context_size_{profondeur}": arrondi(usd * k) for profondeur, usd in zip(("low", "medium", "high"), prix_recherche)}
        supplements["web_search_options"] = {"search_context_size": "low"}
    # Capacités affichées au catalogue ; les outils et les sorties JSON, communs à tous les modèles, n'en sont pas.
    entrees = set((donnees.get("architecture") or {}).get("input_modalities") or [])
    raisonne = any({"reasoning", "include_reasoning"} & set(e.get("supported_parameters") or []) for e in retenus)
    capacites = [c for c, oui in [("images", "image" in entrees), ("generation_images", image),
                                  ("audio_video", bool(entrees & {"audio", "video"})), ("raisonnement", raisonne)] if oui]
    # Configuration d'OpenCode (portail) : sortie maximale, efforts de raisonnement et contenus acceptés.
    publie = modeles_openrouter.get(source) or {}
    maximums = [e["max_completion_tokens"] for e in retenus if e.get("max_completion_tokens")]
    if limite_modele := (publie.get("top_provider") or {}).get("max_completion_tokens"):
        maximums.append(limite_modele)
    faits_techniques = {"contenus_entree": contenus(entrees), "contenus_sortie": contenus(sorties)}
    # Appel d'outils, lu par le portail pour les assistants de code (ticket #178) : quand une requête porte des outils,
    # OpenRouter écarte les points d'accès qui ne les prennent pas, et répond 404 s'il n'en reste aucun. Déclaré pour
    # chaque modèle, vrai ou faux : la mise à jour d'un modèle complète sa déclaration sans en retirer de champ.
    faits_techniques["appel_outils"] = any("tools" in (e.get("supported_parameters") or []) for e in retenus)
    if maximums:
        faits_techniques["max_output_tokens"] = min(maximums)
    raisonnement = publie.get("reasoning") or {}
    efforts = sorted({e for e in raisonnement.get("supported_efforts") or [] if e in ORDRE_EFFORTS}, key=ORDRE_EFFORTS.index)
    if raisonne and efforts:
        faits_techniques["efforts_raisonnement"] = efforts
        if raisonnement.get("default_effort") in efforts:
            faits_techniques["effort_par_defaut"] = raisonnement["default_effort"]
    if image:
        if "jetons_par_image" not in entree:
            raise SystemExit(f"✘ {entree['nom']} : modèle d'images sans jetons_par_image dans la liste blanche")
        # Type d'API et prix indicatif d'une image (deux chiffres significatifs), lus par le portail.
        supplements_info = {"type_api": "image", "prix_image_eur": float(f"{usd_out * k * majoration * entree['jetons_par_image']:.2g}")}
    else:
        supplements_info = {}
    auteur = source.split("/")[0]
    return {
        "model_name": entree["nom"],
        "litellm_params": {
            "model": f"openai/{entree['openrouter']}",
            "api_base": OPENROUTER,
            "api_key": "os.environ/OPENROUTER_API_KEY",
            "input_cost_per_token": arrondi(usd_in * k * majoration),
            "output_cost_per_token": arrondi(usd_out * k * majoration),
            "cache_read_input_token_cost": arrondi(usd_cache["input_cache_read"] * k * majoration),
            "cache_creation_input_token_cost": arrondi(usd_cache["input_cache_write"] * k * majoration),
            **supplements,
            "provider": provider,
        },
        "model_info": {
            "source": SOURCE,
            "fournisseur": "OpenRouter",
            "editeur": EDITEURS.get(auteur, auteur),
            "capacites": capacites,
            "hebergeurs": sorted({e["provider_name"] for e in retenus}),
            "openrouter_model": entree["openrouter"],
            **({"openrouter_cible": cible} if cible else {}),
            "data_level": entree.get("niveau", "N1"),
            "hosting": "UE" if entree["zone"] == "UE" else "HORS_UE",
            "zone": entree["zone"],
            "points_acces": sorted(e["tag"] for e in retenus),
            "pricing_currency": "EUR",
            "fx_rate_usd_eur": cfg["taux_usd_eur"],
            "frais_openrouter": cfg["frais_openrouter"],
            "prix_usd_par_mtoken": [arrondi(usd_in * 1e6), arrondi(usd_out * 1e6)],
            "max_input_tokens": min(e["context_length"] for e in retenus),
            **faits_techniques,
            **supplements_info,
        },
    }


def ecarts(voulu, existant):
    """Champs déclarés par ce script qui diffèrent de la déclaration existante (la clé d'API est ignorée)."""
    lp, mi = existant.get("litellm_params") or {}, existant.get("model_info") or {}
    diff = [f"litellm_params.{k}" for k, v in voulu["litellm_params"].items() if k != "api_key" and lp.get(k) != v]
    return diff + [f"model_info.{k}" for k, v in voulu["model_info"].items() if mi.get(k) != v]


# Règle reprise par supprimer-modele-direct.py et, en variante, par test-liste-blanche.py, faute d'import possible
# (scripts lus sur l'entrée standard) : les changer ensemble.
def est_openrouter(m):
    lp = m.get("litellm_params") or {}
    # JEV passe par l'API System One d'OpenRouter : ce n'est pas un modèle de conversation de la liste blanche, mais
    # un modèle déclaré par declare-modeles-directs.py, avec son fournisseur personnalisé (typesafe/…, ticket #104).
    if str(lp.get("model", "")).startswith("typesafe/"):
        return False
    return "openrouter" in str(lp.get("model", "")) or "openrouter.ai" in str(lp.get("api_base", "")) or (m.get("model_info") or {}).get("source") == SOURCE


cfg = yaml.safe_load(open(LISTE))
noms = [e["nom"] for e in cfg["modeles"]]
# Liste publique des modèles d'OpenRouter, lue une fois : limite de sortie et efforts de raisonnement de chaque modèle.
modeles_openrouter = {m["id"]: m for m in http("GET", f"{OPENROUTER}/models", auth=False)["data"]}
voulus, sans_acces = {}, {}
for e in cfg["modeles"]:
    try:
        voulus[e["nom"]] = declaration(e, cfg, modeles_openrouter)
    except SansPointDAcces as raison:
        sans_acces[e["nom"]] = raison
deja = {}
for m in http("GET", f"{PROXY}/model/info")["data"]:
    deja.setdefault(m["model_name"], []).append(m)

reste = 0
for nom, raison in sans_acces.items():
    etat = "déclaration laissée en l'état" if nom in deja else "non déclaré"
    print(f"✘ {nom} : {raison} ; {etat}")
    reste += 1
for nom, v in voulus.items():
    eur = [v["litellm_params"][c] * 1e6 for c in ("input_cost_per_token", "output_cost_per_token", "cache_read_input_token_cost")]
    resume = f"{v['model_info']['zone']} via {', '.join(v['litellm_params']['provider']['only'])} ; {eur[0]:.4f} € / {eur[1]:.4f} € par Mtoken, cache lu {eur[2]:.4f} €"
    if recherche := v["litellm_params"].get("search_context_cost_per_query"):
        resume += f", recherche {recherche['search_context_size_low']:.4f} € par requête"
    if cible := v["model_info"].get("openrouter_cible"):
        resume += f", alias de {cible}"
    existants = deja.get(nom, [])
    if len(existants) > 1:
        print(f"✘ {nom} : déclaré {len(existants)} fois, à corriger à la main")
        reste += 1
    elif not existants:
        print(f"+ {nom} : {'créé' if agir(nom) else 'à créer'} ({resume})")
        if agir(nom):
            http("POST", f"{PROXY}/model/new", v)
        else:
            reste += 1
    elif d := ecarts(v, existants[0]):
        print(f"~ {nom} : {'mis à jour' if agir(nom) else 'à mettre à jour'} ({', '.join(d)}) ({resume})")
        if agir(nom):
            http("PATCH", f"{PROXY}/model/{existants[0]['model_info']['id']}/update", v)
        else:
            reste += 1
    else:
        print(f"= {nom} : conforme ({resume})")

for nom, liste in deja.items():
    for m in liste:
        lp = m.get("litellm_params") or {}
        if "*" in nom or "*" in str(lp.get("model", "")):
            print(f"✘ {nom} : joker interdit ({lp.get('model')})")
            reste += 1
        elif est_openrouter(m) and nom not in noms:
            print(f"✘ {nom} : modèle OpenRouter hors liste blanche ({lp.get('model')})")
            if supprimer:
                http("POST", f"{PROXY}/model/delete", {"id": m["model_info"]["id"]})
                print("  supprimé")
            else:
                reste += 1

print(f"\n{len(noms)} modèles dans la liste blanche ; {'écarts restants : ' + str(reste) if reste else 'aucun écart'}")
sys.exit(1 if reste else 0)
