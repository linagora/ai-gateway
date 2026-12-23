/**
 * Passe au niveau N3, sans changer leur secret, les clés Expérimental dont tous les modèles sont sortis de l'essai
 * (runbook, « Sortie de l'essai d'un modèle ») : le niveau de la clé change dans le portail (demande) et dans LiteLLM
 * (metadata.data_level, lu par le reporting), et le journal d'audit du portail l'inscrit (KEY_LEVEL_CHANGED). Une clé
 * approuvée et pas encore retirée est convertie aussi : elle serait sinon émise au niveau Expérimental.
 *
 * Le niveau d'un modèle est celui de sa fiche (Gestion › Catalogue) : le script passe après les fiches. Une clé qui garde un
 * modèle Expérimental (JEV, d3-ultra), un modèle sans fiche ou une liste de modèles vide, qui les autorise tous, reste
 * Expérimental. Sans --convertir, le script montre seulement ce qu'il ferait. Idempotent.
 *
 *   cd /opt/linagora-ia
 *   docker compose exec -T portal node --input-type=module - < scripts/convertir-cles-experimentales.mjs
 *   docker compose exec -T portal node --input-type=module - --convertir <uid de l'admin> < scripts/convertir-cles-experimentales.mjs
 *
 * Il tourne dans le conteneur du portail, qui a la base du portail et la clé maître de LiteLLM. Code de sortie : 0 quand
 * tout est listé ou converti ; 1 pour un usage incorrect ou une clé en échec, laissée telle quelle dans le portail (rejouer).
 */
import pg from "pg";

const USAGE = "usage : docker compose exec -T portal node --input-type=module - [--convertir <uid de l'admin>] < scripts/convertir-cles-experimentales.mjs";
const NIVEAU = "N3";

function echec(message) {
  console.log(message);
  process.exit(1);
}

const [option, acteur, ...reste] = process.argv.slice(2);
const admins = (process.env.PORTAL_ADMIN_UIDS ?? "").split(",").map((uid) => uid.trim());
if ((option && option !== "--convertir") || (option && !acteur) || reste.length) echec(USAGE);
if (option && !admins.includes(acteur)) echec(`✘ ${acteur} : absent de PORTAL_ADMIN_UIDS`);

async function litellm(methode, chemin, corps) {
  const reponse = await fetch(process.env.LITELLM_BASE_URL + chemin, {
    method: methode,
    headers: { Authorization: `Bearer ${process.env.LITELLM_MASTER_KEY}`, "Content-Type": "application/json" },
    body: corps && JSON.stringify(corps),
    signal: AbortSignal.timeout(30_000),
  });
  if (!reponse.ok) throw new Error(`${methode} ${chemin.split("?")[0]} : HTTP ${reponse.status} ${(await reponse.text()).slice(0, 300)}`);
  return reponse.json();
}

const lireCle = async (empreinte) => (await litellm("GET", `/key/info?key=${encodeURIComponent(empreinte)}`)).info;

/** Ce que la conversion ne doit pas changer dans LiteLLM : modèles, budget, échéances, blocage, titulaire, autres métadonnées. */
function faitsInchanges(cle) {
  const champs = ["key_alias", "user_id", "team_id", "models", "max_budget", "budget_duration", "budget_reset_at", "expires", "blocked", "rpm_limit", "tpm_limit"];
  return JSON.stringify([...champs.map((champ) => cle[champ]), { ...cle.metadata, data_level: null }]);
}

/** Niveau N3 dans LiteLLM : /key/update garde les champs omis, mais remplace les métadonnées en entier (1.102.1). */
async function convertirDansLiteLLM(empreinte) {
  const avant = await lireCle(empreinte);
  await litellm("POST", "/key/update", { key: empreinte, metadata: { ...avant.metadata, data_level: NIVEAU } });
  const apres = await lireCle(empreinte);
  if (apres.metadata?.data_level !== NIVEAU || faitsInchanges(apres) !== faitsInchanges(avant)) {
    throw new Error("clé relue différente de l'attendu dans LiteLLM : à vérifier à la main");
  }
}

const base = new pg.Client({ connectionString: process.env.DATABASE_URL });
await base.connect();
const { rows: fiches } = await base.query('SELECT "modelName", "dataLevel" FROM "CatalogEntry"');
const niveaux = new Map(fiches.map((f) => [f.modelName, f.dataLevel]));
const { rows: demandes } = await base.query(
  `SELECT id, status, "keyAlias", "keyTokenId", "approvedModels" FROM "AccessRequest"
   WHERE kind = 'CLE' AND "dataLevel" = 'EXP' AND status IN ('APPROUVEE', 'CLE_EMISE') ORDER BY "createdAt"`,
);

let converties = 0, gardees = 0, echecs = 0;
for (const { id, status, keyAlias, keyTokenId, approvedModels } of demandes) {
  const nom = keyAlias ?? `demande ${id}, clé à retirer`;
  try {
    // Une clé émise est jugée sur les modèles qu'elle appelle vraiment, ceux de LiteLLM.
    const modeles = status === "CLE_EMISE" ? (await lireCle(keyTokenId)).models : approvedModels;
    const bloquants = modeles.filter((m) => niveaux.get(m) !== NIVEAU);
    if (!modeles.length || bloquants.length) {
      gardees++;
      console.log(`• ${nom} : reste Expérimental (${bloquants.map((m) => `${m} ${niveaux.get(m) ?? "sans fiche"}`).join(", ") || "tous les modèles"})`);
      continue;
    }
    if (option) {
      await base.query("BEGIN");
      const { rowCount } = await base.query(
        `UPDATE "AccessRequest" SET "dataLevel" = $1::"DataLevel", "updatedAt" = now() AT TIME ZONE 'utc'
         WHERE id = $2 AND "dataLevel" = 'EXP' AND status::text = $3 AND "keyTokenId" IS NOT DISTINCT FROM $4`,
        [NIVEAU, id, status, keyTokenId],
      );
      if (rowCount !== 1) throw new Error("demande modifiée entre-temps : à rejouer");
      await base.query(`INSERT INTO "AuditLog" (at, "actorUid", action, "targetId", details) VALUES (now() AT TIME ZONE 'utc', $1, 'KEY_LEVEL_CHANGED', $2, $3)`, [
        acteur,
        id,
        { alias: keyAlias, ancienNiveau: "EXP", niveau: NIVEAU },
      ]);
      // LiteLLM en dernier : s'il refuse, le portail ne change pas.
      if (status === "CLE_EMISE") await convertirDansLiteLLM(keyTokenId);
      await base.query("COMMIT");
    }
    converties++;
    console.log(`${option ? "✔" : "•"} ${nom} : ${option ? "passée" : "à passer"} de EXP à ${NIVEAU} (${modeles.join(", ")})`);
  } catch (e) {
    await base.query("ROLLBACK");
    echecs++;
    console.log(`✘ ${nom} : ${e.message}`);
  }
}
await base.end();
console.log(`${converties} clé(s) ${option ? "converties" : "à convertir"}, ${gardees} gardée(s) au niveau Expérimental, ${echecs} en échec`);
if (!option) console.log("Rien n'est modifié. Après confirmation : même commande avec --convertir <uid de l'admin>.");
process.exit(echecs ? 1 : 0);
