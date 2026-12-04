// Print an HTML file to PDF with Chromium (Playwright): node pdf.js IN.html OUT.pdf
const { chromium } = require("playwright");
const path = require("path");

(async () => {
  const [src, out] = process.argv.slice(2);
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto("file://" + path.resolve(src), { waitUntil: "load" });
  await page.pdf({
    path: out, format: "A4", printBackground: true, displayHeaderFooter: true,
    headerTemplate: "<span></span>",
    footerTemplate: '<div style="font: 8px sans-serif; color: #555; width: 100%; padding: 0 16mm; display: flex; justify-content: space-between;">'
      + '<span>HERC-SE User\'s Guide</span><span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>',
    margin: { top: "16mm", bottom: "18mm", left: "16mm", right: "16mm" },
  });
  await browser.close();
})();
