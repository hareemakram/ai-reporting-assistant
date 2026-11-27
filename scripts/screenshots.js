// Capture UI screenshots of a running server: node scripts/screenshots.js [baseUrl] [outDir] [scale]
const { chromium } = require("playwright");
const base = process.argv[2] || "http://localhost:8000";
const out = process.argv[3] || "docs/screenshots";
const scale = Number(process.argv[4] || 2);

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 }, deviceScaleFactor: scale });
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });

  await page.goto(base, { waitUntil: "networkidle" });
  await page.waitForSelector(".tile:not(.skeleton)");
  await page.waitForTimeout(1200);
  await page.screenshot({ path: `${out}/01-overview-dark.png` });

  const ask = async (q) => {
    await page.fill("#input", q);
    await page.press("#input", "Enter");
    await page.waitForFunction(() => !document.querySelector("#sendBtn").disabled, null, { timeout: 60000 });
    await page.waitForTimeout(900);
  };
  await page.click('[data-view="analyst"]');
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${out}/02-analyst-empty.png` });
  await ask("Show churn rate by region over time");
  await page.screenshot({ path: `${out}/03-answer-chart.png` });
  await ask("Top 5 products by revenue this quarter");
  await page.click(".msg-ai:last-child .tab:nth-child(3)"); // SQL tab
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${out}/04-answer-sql.png` });
  await ask("Give me an executive summary of last month");
  await page.screenshot({ path: `${out}/05-summary-table.png` });

  await page.click("#themeBtn");
  await page.click('[data-view="overview"]');
  await page.waitForTimeout(900);
  await page.screenshot({ path: `${out}/06-overview-light.png` });
  await page.click('[data-view="data"]');
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${out}/07-data-dictionary.png` });
  await page.click("#themeBtn");

  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: scale });
  mobile.on("pageerror", (e) => errors.push(e.message));
  await mobile.goto(base, { waitUntil: "networkidle" });
  await mobile.waitForSelector(".tile:not(.skeleton)");
  await mobile.waitForTimeout(1000);
  await mobile.screenshot({ path: `${out}/08-mobile.png` });

  await browser.close();
  if (errors.length) { console.error("Page errors:\n" + errors.join("\n")); process.exit(1); }
  console.log("Screenshots written to", out);
})();
