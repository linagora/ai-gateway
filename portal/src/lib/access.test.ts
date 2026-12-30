import { describe, expect, test } from "vitest";
import { type AccessContext, decideServiceAccess } from "./access";

const portalOrigin = "https://ai-gateway.linagora.com";
const ctx: AccessContext = {
  portalOrigin,
  originalUri: "/",
  reportingUidsSetting: "hlefevre, pmartin",
  identitySecret: "secret-de-test-de-trente-deux-caracteres-au-moins",
};

/** Identité portée par le jeton remis à Superset (signature vérifiée par identite-signee.test.ts et par Superset). */
function identiteTransmise(decision: ReturnType<typeof decideServiceAccess>) {
  if (decision.kind !== "allow") throw new Error(`accès refusé : ${decision.kind}`);
  const { sub, role, email, name } = JSON.parse(Buffer.from(decision.headers["X-Portal-Identity"].split(".")[1], "base64url").toString());
  return { uid: sub, role, email, name };
}

describe("point de contrôle de /admin et /stats", () => {
  test("sans session, renvoie vers la connexion du portail puis vers l'adresse demandée", () => {
    expect(decideServiceAccess(null, "admin", { ...ctx, originalUri: "/admin/ui/?page=models" })).toEqual({
      kind: "login",
      location: "https://ai-gateway.linagora.com/api/auth/signin?callbackUrl=https%3A%2F%2Fai-gateway.linagora.com%2Fadmin%2Fui%2F%3Fpage%3Dmodels",
    });
  });

  test("une adresse de retour qui n'est pas un chemin local est remplacée par l'accueil (pas de redirection ouverte)", () => {
    for (const originalUri of ["@evil.example/x", "//evil.example/x", "https://evil.example/"]) {
      expect(decideServiceAccess(null, "stats", { ...ctx, originalUri })).toEqual({
        kind: "login",
        location: "https://ai-gateway.linagora.com/api/auth/signin?callbackUrl=https%3A%2F%2Fai-gateway.linagora.com%2F",
      });
    }
  });

  const admin = { uid: "mmaudet", email: "mmaudet@example.org", name: "Michel-Marie Maudet", isAdmin: true };
  const salarie = { uid: "jdurand", email: "jdurand@example.org", name: "Jean Durand", isAdmin: false };
  const lectrice = { uid: "hlefevre", email: "hlefevre@example.org", name: "Hélène Lefèvre", isAdmin: false };

  test("un admin accède à la console LiteLLM, qui a son propre compte et ne reçoit pas son identité", () => {
    expect(decideServiceAccess(admin, "admin", ctx)).toEqual({ kind: "allow", headers: {} });
  });

  test("un salarié qui n'est pas admin est refusé sur la console LiteLLM", () => {
    expect(decideServiceAccess(salarie, "admin", ctx)).toEqual({ kind: "deny" });
  });

  test("une lectrice du reporting ne passe pas pour autant sur la console LiteLLM", () => {
    expect(decideServiceAccess(lectrice, "admin", ctx)).toEqual({ kind: "deny" });
  });

  test("une lectrice listée dans PORTAL_REPORTING_UIDS accède à Superset en lecture, son identité étant transmise", () => {
    expect(identiteTransmise(decideServiceAccess(lectrice, "stats", ctx))).toEqual({
      uid: "hlefevre",
      role: "reader",
      email: "hlefevre@example.org",
      name: "Hélène Lefèvre",
    });
  });

  test("un admin accède à Superset en tant qu'admin", () => {
    expect(identiteTransmise(decideServiceAccess(admin, "stats", ctx))).toMatchObject({ uid: "mmaudet", role: "admin" });
  });

  test("un salarié hors des listes est refusé sur Superset", () => {
    expect(decideServiceAccess(salarie, "stats", ctx)).toEqual({ kind: "deny" });
  });

  test("sans secret pour signer l'identité, personne n'accède à Superset", () => {
    expect(() => decideServiceAccess(admin, "stats", { ...ctx, identitySecret: undefined })).toThrow("PORTAL_IDENTITY_SECRET");
  });
});
