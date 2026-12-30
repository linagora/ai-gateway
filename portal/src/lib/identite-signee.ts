import { createHmac } from "node:crypto";

/**
 * Identité transmise à Superset : un jeton JWT (HS256) que le portail signe à chaque requête et que Superset vérifie
 * (infra/superset/identite_portail.py). Un nom écrit dans un en-tête ne prouve rien : un autre service du serveur peut
 * l'envoyer. Le jeton ne vaut que pour Superset, et deux minutes : une requête peut attendre son tour dans Superset.
 */
export interface IdentiteTransmise {
  uid: string;
  role: "admin" | "reader";
  email: string;
  name: string;
}

const VALIDITE_SECONDES = 120;
const LONGUEUR_MINIMALE_DU_SECRET = 32;

export function signerIdentite({ uid, ...identite }: IdentiteTransmise, secret: string | undefined, maintenant = new Date()): string {
  if (!secret || secret.length < LONGUEUR_MINIMALE_DU_SECRET) {
    throw new Error(`PORTAL_IDENTITY_SECRET absent ou trop court (${LONGUEUR_MINIMALE_DU_SECRET} caractères au moins) : accès à Superset refusé.`);
  }
  const emisLe = Math.floor(maintenant.getTime() / 1000);
  const revendications = { iss: "portail", aud: "superset", sub: uid, ...identite, iat: emisLe, exp: emisLe + VALIDITE_SECONDES };
  const aSigner = `${base64url({ alg: "HS256", typ: "JWT" })}.${base64url(revendications)}`;
  return `${aSigner}.${createHmac("sha256", secret).update(aSigner).digest("base64url")}`;
}

const base64url = (valeur: object) => Buffer.from(JSON.stringify(valeur)).toString("base64url");
