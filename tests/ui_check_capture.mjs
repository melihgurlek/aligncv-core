// Does the bookmarklet actually survive a real HTTPS origin?
// Mixed content and Private Network Access both apply here, so this runs the real thing:
// a fake https://www.linkedin.com page in Chromium, running the real bookmarklet source.
//   node tests/ui_check_capture.mjs     (needs the app on :8077)
import { chromium } from 'playwright';

const APP = 'http://127.0.0.1:8077';
const results = [];
const ok = (n, c) => results.push([n, !!c]);

const bookmarklet = (await (await fetch(APP + '/bookmarklet')).text())
  .match(/href="(javascript:[^"]+)"/)[1]
  .replace(/&amp;/g, '&').replace(/&quot;/g, '"').replace(/&#x27;/g, "'")
  .replace('http://127.0.0.1:8000', APP);

const browser = await chromium.launch();
const ctx = await browser.newContext({ ignoreHTTPSErrors: true });
const page = await ctx.newPage();

// serve a job posting from a genuine https origin
await page.route('https://www.linkedin.com/**', r => r.fulfill({
  status: 200, contentType: 'text/html',
  body: `<html><body><h1>Backend Engineer</h1>
         <nav>Home My Network Jobs Try Premium for free</nav>
         <main><p>Orbita is hiring a Backend Engineer in Istanbul. We run Go services on PostgreSQL
         and Redis, containerised with Docker. You will own latency and cache behaviour.</p></main>
         <aside><h2>People also viewed</h2><ul><li>Staff Platform Engineer at Getir</li>
         <li>Data Engineer at Trendyol</li></ul></aside>
         <footer>Cookie Policy User Agreement</footer></body></html>`,
}));
await ctx.route('**/api/posting/read', r => r.fulfill({ status:200, contentType:'application/json',
  body: JSON.stringify({ company:'Orbita', role:'Backend Engineer' }) }));

await page.goto('https://www.linkedin.com/jobs/view/123', { waitUntil: 'domcontentloaded' });
ok('posting page is a real https origin', page.url().startsWith('https://'));

const opened = ctx.waitForEvent('page', { timeout: 15000 });
await page.evaluate(src => {                       // run the bookmarklet exactly as a bookmark would
  const s = document.createElement('script');
  s.textContent = decodeURIComponent(src.replace(/^javascript:/, ''));
  document.body.appendChild(s);
}, bookmarklet);

let app = null;
try { app = await opened; } catch {}
ok('https page can post to localhost', !!app);

if (app) {
  await app.waitForLoadState('networkidle');
  await app.waitForTimeout(1200);
  const form = app.locator('[data-t=intake]');
  ok('AlignCV opens on the intake form', await form.count() === 1);
  const captured = await form.locator('textarea').inputValue();
  ok('the posting came across',          captured.includes('Orbita is hiring'));
  ok('page chrome left behind',          !captured.includes('Try Premium') && !captured.includes('Cookie Policy'));
  ok('other jobs left behind',           !captured.includes('Getir') && !captured.includes('Trendyol'));
  ok('the source link came across',      (await form.locator('input').nth(2).inputValue()).includes('linkedin.com'));
  const inputs = form.locator('input');
  ok('company read out of the posting',  (await inputs.nth(0).inputValue()) === 'Orbita');
  ok('role read out of the posting',     (await inputs.nth(1).inputValue()) === 'Backend Engineer');
}

await browser.close();
let bad = 0;
for (const [n, p] of results) { if (!p) bad++; console.log((p ? '  ok   ' : '  FAIL ') + n); }
console.log(bad ? `\n${bad} of ${results.length} FAILED` : `\nall ${results.length} passed`);
process.exit(bad ? 1 : 0);
