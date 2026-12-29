import { type APIResponse, type Browser, type BrowserContext, expect, test } from "@playwright/test";

/*
 * Point de contrôle de /admin et /stats : Caddy de dev (dev/Caddyfile, même fragment que la production) → portail → service
 * factice qui affiche l'identité et les cookies reçus. Lecteur du reporting : PORTAL_REPORTING_UIDS=lecteur-e2e.
 */
const gate = "http://localhost:54600";
const suffix = Date.now().toString(36);
const admin = { uid: "mmaudet", email: "mmaudet@linagora.com", name: "Admin E2E" };
const lectrice = { uid: "lecteur-e2e", email: "lecteur-e2e@example.org", name: "Hélène Lecteur" };
const salarie = { uid: `e2e-${suffix}`, email: `e2e-${suffix}@example.org`, name: `Salarié ${suffix}` };

test.describe.configure({ mode: "serial" });

const sessions: Partial<Record<"admin" | "lectrice" | "salarie" | "anonyme", BrowserContext>> = {};

async function loggedIn(browser: Browser, user: typeof admin): Promise<BrowserContext> {
  const context = await browser.newContext();
  const page = await context.newPage();
  await page.goto("/");
  await page.getByRole("button", { name: /LemonLDAP/ }).click();
  await page.locator('input[name="username"]').fill(user.uid);
  await page.locator('textarea[name="claims"]').fill(JSON.stringify({ email: user.email, name: user.name }));
  await page.getByRole("button", { name: "Sign-in" }).click();
  await expect(page.getByRole("heading", { name: `Bonjour ${user.name}` })).toBeVisible();
  await page.close();
  return context;
}

test.beforeAll(async ({ browser }) => {
  sessions.admin = await loggedIn(browser, admin);
  sessions.lectrice = await loggedIn(browser, lectrice);
  sessions.salarie = await loggedIn(browser, salarie);
  sessions.anonyme = await browser.newContext();
});

test.afterAll(async () => {
  await Promise.all(Object.values(sessions).map((s) => s?.close()));
});

/** Ce que le service a reçu, l'identité étant lue dans le jeton signé par le portail. */
async function recu(response: APIResponse) {
  const { service, identite, cookies } = (await response.json()) as { service: string; identite: string; cookies: string };
  if (!identite) return { service, cookies };
  const { sub, role, email, name } = JSON.parse(Buffer.from(identite.split(".")[1], "base64url").toString());
  return { service, cookies, identite: { uid: sub, role, email, name } };
}

test("un admin passe sur /admin, sans que le service reçoive son identité ni ses cookies du portail", async () => {
  const response = await sessions.admin!.request.get(`${gate}/admin/ui/`, { maxRedirects: 0 });
  expect(await recu(response)).toEqual({ service: "/admin/ui/", cookies: expect.not.stringContaining("portal.") });
});

test("un salarié qui n'est pas admin est refusé sur /admin", async () => {
  const response = await sessions.salarie!.request.get(`${gate}/admin/ui/`, { maxRedirects: 0 });
  expect({ status: response.status(), accesReserve: (await response.text()).includes("Accès réservé") }).toEqual({ status: 403, accesReserve: true });
});

test("la page de refus s'affiche dans la langue de la requête : choix mémorisé du portail, sinon langue du navigateur", async () => {
  const refus = async (headers: Record<string, string>) => {
    const response = await sessions.salarie!.request.get(`${gate}/admin/ui/`, { headers, maxRedirects: 0 });
    return { status: response.status(), texte: await response.text() };
  };
  expect(await refus({ "Accept-Language": "fr-FR,fr;q=0.9" })).toMatchObject({ status: 403, texte: expect.stringContaining("Accès réservé") });
  const anglais = await refus({ "Accept-Language": "en-US,en;q=0.9" });
  expect(anglais).toMatchObject({ status: 403, texte: expect.stringContaining("Access restricted") });
  expect(anglais.texte).toContain('<html lang="en">');
  const session = (await sessions.salarie!.cookies()).map((c) => `${c.name}=${c.value}`).join("; ");
  expect(await refus({ "Accept-Language": "fr-FR", Cookie: `${session}; portal.langue=en` })).toMatchObject({
    status: 403,
    texte: expect.stringContaining("Access restricted"),
  });
});

test("une lectrice du reporting passe sur /stats en lecture : le service reçoit son identité signée, pas ses cookies du portail", async () => {
  const portail = (await sessions.lectrice!.cookies()).filter((c) => c.name.startsWith("portal.")).map((c) => `${c.name}=${c.value}`);
  const response = await sessions.lectrice!.request.get(`${gate}/stats/superset/welcome/`, {
    headers: { Cookie: ["superset_session=celle-du-service", ...portail].join("; ") },
    maxRedirects: 0,
  });
  expect(await recu(response)).toEqual({
    service: "/stats/superset/welcome/",
    cookies: "superset_session=celle-du-service",
    identite: { uid: "lecteur-e2e", role: "reader", email: "lecteur-e2e@example.org", name: "Hélène Lecteur" },
  });
});

test("une lectrice du reporting est refusée sur /admin", async () => {
  const response = await sessions.lectrice!.request.get(`${gate}/admin/ui/`, { maxRedirects: 0 });
  expect(response.status()).toBe(403);
});

test("sans session, /stats renvoie vers la connexion du portail puis vers l'adresse demandée", async () => {
  const response = await sessions.anonyme!.request.get(`${gate}/stats/tableaux?id=3`, { maxRedirects: 0 });
  expect({ status: response.status(), location: response.headers()["location"] }).toEqual({
    status: 302,
    location: "http://localhost:3100/api/auth/signin?callbackUrl=http%3A%2F%2Flocalhost%3A3100%2Fstats%2Ftableaux%3Fid%3D3",
  });
});

test("un en-tête d'identité forgé par le client est ignoré", async () => {
  const forge = { headers: { "X-Portal-Identity": "e30.e30.forge" }, maxRedirects: 0 };
  const anonyme = await sessions.anonyme!.request.get(`${gate}/stats/`, forge);
  const salarieForge = await sessions.salarie!.request.get(`${gate}/stats/`, forge);
  expect({ anonyme: anonyme.status(), salarie: salarieForge.status() }).toEqual({ anonyme: 302, salarie: 403 });
  expect((await recu(await sessions.admin!.request.get(`${gate}/stats/`, forge))).identite).toMatchObject({ uid: "mmaudet", role: "admin" });
  expect(await recu(await sessions.admin!.request.get(`${gate}/admin/ui/`, forge))).not.toHaveProperty("identite");
});
