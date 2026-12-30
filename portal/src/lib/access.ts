import { parseUidList, type SessionUser } from "./auth-user";
import { signerIdentite } from "./identite-signee";

/**
 * Point de contrôle des services exposés sous le domaine du portail : Caddy interroge le portail
 * (forward_auth) avant chaque requête vers /admin (console LiteLLM) et /stats (Superset). Un seul
 * client OIDC (le portail) ; les listes d'uid autorisés sont gérées par Linagora, pas par le SSO.
 */
export type GatedService = "admin" | "stats";

export type AccessDecision = { kind: "allow"; headers: Record<string, string> } | { kind: "login"; location: string } | { kind: "deny" };

export interface AccessContext {
  /** Origine publique du portail (AUTH_URL). */
  portalOrigin: string;
  /** Chemin demandé à l'origine (X-Forwarded-Uri), pour y revenir après la connexion. */
  originalUri: string | null;
  /** Valeur brute de PORTAL_REPORTING_UIDS. */
  reportingUidsSetting: string | undefined;
  /** Secret partagé avec Superset (PORTAL_IDENTITY_SECRET), qui signe l'identité transmise. */
  identitySecret: string | undefined;
}

export function decideServiceAccess(user: SessionUser | null, service: GatedService, ctx: AccessContext): AccessDecision {
  if (!user) {
    const callbackUrl = `${ctx.portalOrigin}${localPath(ctx.originalUri)}`;
    return { kind: "login", location: `${ctx.portalOrigin}/api/auth/signin?callbackUrl=${encodeURIComponent(callbackUrl)}` };
  }
  // La console LiteLLM a son propre compte : elle ne reçoit pas l'identité.
  if (service === "admin") return user.isAdmin ? { kind: "allow", headers: {} } : { kind: "deny" };
  if (user.isAdmin) return allowStats(user, "admin", ctx.identitySecret);
  if (parseUidList(ctx.reportingUidsSetting).includes(user.uid)) return allowStats(user, "reader", ctx.identitySecret);
  return { kind: "deny" };
}

/** Superset n'accepte que l'identité signée par le portail. */
function allowStats({ uid, email, name }: SessionUser, role: "admin" | "reader", secret: string | undefined): AccessDecision {
  return { kind: "allow", headers: { "X-Portal-Identity": signerIdentite({ uid, role, email, name }, secret) } };
}

/** Seul un chemin local (« /… » mais pas « //… ») peut servir d'adresse de retour. */
function localPath(uri: string | null): string {
  return uri && uri.startsWith("/") && !uri.startsWith("//") ? uri : "/";
}
