// Screenshots of the Radar against a running app on :8077. node tests/radar_shots.mjs <outdir>
// Reads only, apart from marking the Radar opened; never builds, saves or checks.
import { chromium } from 'playwright';
const OUT = process.argv[2] || 'build/shots';
const BASE = 'http://127.0.0.1:8077';
const browser = await chromium.launch();
const errors = [];
async function page(opts) {
  const p = await browser.newPage(opts);
  p.on('pageerror', e => errors.push(String(e)));
  p.on('console', m => m.type() === 'error' && errors.push(m.text()));
  p.setDefaultTimeout(10000);
  return p;
}
const wide = await page({ viewport: { width: 1920, height: 1080 } });
await wide.goto(BASE);
await wide.waitForSelector('[data-t=company]');
await wide.screenshot({ path: `${OUT}/0-app-with-badge.png` });
await wide.click('#radarbtn');
await wide.waitForSelector('[data-t=radar]');
await wide.screenshot({ path: `${OUT}/1-radar.png` });
await wide.screenshot({ path: `${OUT}/1b-radar-full.png`, fullPage: false });
// expand the first card's requirement list
await wide.locator('[data-t=radar-card] button[aria-expanded]').first().click();
await wide.screenshot({ path: `${OUT}/2-radar-requirements.png` });
// scroll the document to the bottom sections
await wide.evaluate(() => { const d = document.querySelector('#doc'); d.scrollTop = d.scrollHeight; });
await wide.screenshot({ path: `${OUT}/3-radar-bottom.png` });
// watchlist
await wide.click('[aria-label=Watchlist]');
await wide.waitForSelector('[data-t=watchlist]');
await wide.screenshot({ path: `${OUT}/4-watchlist.png` });
await wide.fill('[data-t=watch-query]', 'Trendyol');
await wide.keyboard.press('Enter');
await wide.waitForSelector('[data-t=watch-candidate]', { timeout: 30000 }).catch(() => {});
await wide.screenshot({ path: `${OUT}/5-watch-find.png` });
await wide.click('#modalx');
// discard if it complains
if (await wide.locator('#bankdiscard').count()) await wide.click('#bankdiscard');
// tailor from the first card: fills the intake, does not build
await wide.locator('[data-t=radar-card] button:has-text("Tailor")').first().click();
await wide.waitForSelector('[data-t=intake-verdict]');
await wide.screenshot({ path: `${OUT}/6-tailor-from-radar.png` });

const narrow = await page({ viewport: { width: 1280, height: 800 } });
await narrow.goto(BASE);
await narrow.waitForSelector('[data-t=company]', { state: 'attached' });
await narrow.click('#navtoggle');
await narrow.click('#drawerradar');
await narrow.waitForSelector('[data-t=radar]');
await narrow.waitForTimeout(400);
await narrow.screenshot({ path: `${OUT}/7-radar-1280.png` });

const phone = await page({ viewport: { width: 390, height: 844 }, isMobile: true });
await phone.goto(BASE);
await phone.waitForSelector('#navtoggle');
await phone.click('#navtoggle');
await phone.click('#drawerradar');
await phone.waitForSelector('[data-t=radar]');
await phone.waitForTimeout(400);                       // the drawer slides shut
await phone.screenshot({ path: `${OUT}/8-radar-phone.png` });
const overflow = await phone.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
console.log('phone horizontal overflow:', overflow);

const dark = await page({ viewport: { width: 1920, height: 1080 }, colorScheme: 'dark' });
await dark.goto(BASE);
await dark.waitForSelector('[data-t=company]');
await dark.click('#radarbtn');
await dark.waitForSelector('[data-t=radar]');
await dark.screenshot({ path: `${OUT}/9-radar-dark.png` });
console.log(errors.length ? errors.join('\n') : 'no page errors');
await browser.close();
