// Screenshots of the documentation lab (doclab.py) for the README and the guide.
//
//   node docs/guide/capture.js [OUTDIR] [NAME...]
//
// Needs Playwright (require("playwright") with its Chromium).  OUTDIR defaults
// to screenshots/; give names to take only those.  Each shot logs on to the SE
// (9950) or the HMC (9960) as SYSPROG, opens a window and saves NAME.png at
// 1280x800, scale 2, as the README's screenshots are.
const { chromium } = require("playwright");
const path = require("path");

const SE = "http://127.0.0.1:9950/", HMC = "http://127.0.0.1:9960/";
const last = ".window:last-of-type";
const cpc = (name) => `S.cpcs.find((c) => c.name === "${name}")`;
const image = (c, n) => `({ kind: "image", cpc: ${cpc(c)}, image: ${cpc(c)}.images.find((i) => i.name === "${n}") })`;

const SHOTS = {
  "72-activity-details": [SE, async (p) => {
    await p.evaluate(`activityDetails(${cpc("03E5DE")})`);
    await p.waitForTimeout(6000);
  }],
  "73-activity-profiles": [SE, async (p) => {
    await p.evaluate(`activityProfiles(${cpc("03E5DE")})`);
    await p.waitForTimeout(1200);
  }],
  "74-shadow-files": [SE, async (p) => {
    await p.evaluate(`shadowFiles(${cpc("03E5DE")}, "LINUX01")`);
    await p.waitForTimeout(1500);
  }],
  "75-automatic-operator": [SE, async (p) => {
    await p.evaluate(`automaticOperator(${image("03E5DE", "LINUX01")})`);
    await p.waitForTimeout(1200);
    await p.fill(`${last} input[placeholder^='Paste']`, "IEE800D REPLY 01 IPL DONE?");
    await p.waitForTimeout(300);
  }],
  "76-shared-dasd-server": [HMC, async (p) => {
    await p.evaluate("sharedDasdServer()");
    await p.waitForTimeout(1200);
    await p.click(`${last} .nb-tab >> text=Devices`);
    await p.waitForTimeout(300);
  }],
  "77-shared-dasd-device": [HMC, async (p) => {
    await p.evaluate("sharedDasdServer()");
    await p.waitForTimeout(1200);
    await p.click(`${last} .nb-tab >> text=Devices`);
    await p.click(`${last} tbody tr`);
    await p.click(`${last} button >> text=Change...`);
    await p.waitForTimeout(400);
  }],
  "80-change-removable-media": [SE, async (p) => {
    await p.evaluate(`openChangeMedia([${image("03E5DE", "LINUX01")}])`);
    await p.waitForTimeout(1200);
    await p.selectOption(`${last} select`, "zvm-rsu.tar");
    await p.waitForTimeout(300);
  }],
};

async function logon(browser, url) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 });
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(e.message));
  await page.goto(url);
  await page.waitForSelector("input[type=password]", { timeout: 15000 });
  await (await page.$$("input"))[0].fill("SYSPROG");
  await page.fill("input[type=password]", "PASSWORD");
  await page.keyboard.press("Enter");
  await page.waitForFunction("typeof S !== \"undefined\" && S.cpcs && S.cpcs.length && S.workplace", null, { timeout: 15000 });
  await page.waitForTimeout(1500);
  return page;
}

(async () => {
  const [out = path.join(__dirname, "..", "..", "screenshots"), ...names] = process.argv.slice(2);
  const browser = await chromium.launch();
  let failed = 0;
  for (const [name, [url, steps]] of Object.entries(SHOTS)) {
    if (names.length && !names.includes(name)) continue;
    const page = await logon(browser, url);
    try {
      // Close what opens at logon (Tip of the Day and the like).
      await page.evaluate(() => { for (const w of [...WM.windows]) if (w !== S.workplace) w.close(); });
      await steps(page);
      await page.screenshot({ path: path.join(out, `${name}.png`) });
      console.log(page.errors.length ? `${name}: page errors: ${page.errors.join("; ")}` : `${name}.png`);
      failed += page.errors.length ? 1 : 0;
    } catch (e) {
      console.log(`${name}: FAILED: ${e.message}`);
      failed++;
    }
    await page.close();
  }
  await browser.close();
  process.exit(failed ? 1 : 0);
})();
