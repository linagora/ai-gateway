import { readFileSync } from "node:fs";
import { describe, expect, test } from "vitest";
import { signerIdentite } from "./identite-signee";

/** Le jeton de référence, que les tests de Superset acceptent aussi (infra/superset/tests/test_identite_portail.py). */
const reference = JSON.parse(readFileSync(new URL("../../../infra/superset/tests/jeton-de-reference.json", import.meta.url), "utf8")) as {
  secret: string;
  signeLe: string;
  identite: { uid: string; role: "admin" | "reader"; email: string; name: string };
  jeton: string;
};

describe("identité signée pour Superset", () => {
  test("signe le jeton de référence, celui que Superset accepte", () => {
    expect(signerIdentite(reference.identite, reference.secret, new Date(reference.signeLe))).toBe(reference.jeton);
  });

  test("refuse de signer sans secret, ou avec un secret trop court pour en être un", () => {
    for (const secret of [undefined, "", "__GENERATE__"]) {
      expect(() => signerIdentite(reference.identite, secret)).toThrow("PORTAL_IDENTITY_SECRET");
    }
  });
});
