// Does the capture extension get a posting into AlignCV?
// It runs the real unpacked extension in Chromium against fake job pages served from real https
// origins. The extension points at :8000; this redirects that to the test app on :8077, and stubs
// the posting reader so no model is called and nothing is written.
//   node tests/ui_check_extension.mjs     (needs the app on :8077)
import { chromium } from 'playwright';
import { fileURLToPath } from 'url';
import { cpSync, mkdtempSync, readFileSync, writeFileSync, rmSync } from 'fs';
import { tmpdir } from 'os';
import { join } from 'path';

const APP = 'http://127.0.0.1:8077';
// A test cannot click the toolbar, so it cannot be granted activeTab. A copy of the extension gets
// the one test site as a host permission instead, standing in for that click's grant.
const EXT = mkdtempSync(join(tmpdir(), 'aligncv-ext-'));
cpSync(fileURLToPath(new URL('../extension', import.meta.url)), EXT, { recursive: true });
const manifest = JSON.parse(readFileSync(join(EXT, 'manifest.json'), 'utf8'));
writeFileSync(join(EXT, 'manifest.json'), JSON.stringify({ ...manifest, host_permissions: ['https://jobs.example.com/*'] }));
const results = [];
const ok = (n, c) => results.push([n, !!c]);

const ctx = await chromium.launchPersistentContext('', {
  channel: 'chromium', headless: true, ignoreHTTPSErrors: true,
  args: [`--disable-extensions-except=${EXT}`, `--load-extension=${EXT}`],
});
await ctx.route('http://127.0.0.1:8000/**', r => r.continue({ url: r.request().url().replace(':8000', ':8077') }));
await ctx.route('**/api/posting/read', r => r.fulfill({ status: 200, contentType: 'application/json',
  body: JSON.stringify({ company: 'Orbita', role: 'Backend Engineer' }) }));
await ctx.route('**/api/apps', r => r.fulfill({ status: 204 }));   // never create anything

const intake = async page => {
  try { await page.waitForSelector('[data-t=intake] textarea', { timeout: 15000 }); }
  catch { return { text: '', link: '', hash: '(no intake form)' }; }
  await page.waitForTimeout(400);
  const form = page.locator('[data-t=intake]');
  return { text: await form.locator('textarea').inputValue(),
           link: await form.locator('input').nth(2).inputValue(),
           hash: await page.evaluate(() => location.hash) };
};

// 1. The app takes a posting from the fragment and clears it.
{
  const page = await ctx.newPage();
  const cap = { text: 'Orbita is hiring a Backend Engineer in Istanbul. Go, PostgreSQL, Redis, Docker. '.repeat(3),
                url: 'https://jobs.example.com/42' };
  await page.goto(APP + '/#capture=' + encodeURIComponent(JSON.stringify(cap)));
  const r = await intake(page);
  ok('fragment: the posting came across', r.text.includes('Orbita is hiring'));
  ok('fragment: the link came across',    r.link === cap.url);
  ok('fragment: cleared from the address bar', r.hash === '');
  await page.close();
}

// 2. LinkedIn: the floating button reads the detail panel, not the list or the sidebar.
await ctx.route('https://www.linkedin.com/**', r => r.fulfill({ status: 200, contentType: 'text/html', body: `
  <html><body><nav>Home My Network Jobs Try Premium for free</nav>
  <main>
    <ul class="jobs-search-results-list"><li>Staff Platform Engineer at Getir</li><li>Data Engineer at Trendyol</li></ul>
    <div class="jobs-search__job-details--container">
      <div class="job-details-jobs-unified-top-card__company-name"><a>Orbita</a></div>
      <h1 class="job-details-jobs-unified-top-card__job-title">Backend Engineer</h1>
      <div id="job-details"><p>We run Go services on PostgreSQL and Redis, containerised with Docker.
        You will own latency and cache behaviour across the platform.</p></div>
    </div>
  </main>
  <aside><h2>People also viewed</h2><p>Unity Developer at Peak</p></aside>
  <footer>Cookie Policy User Agreement</footer></body></html>` }));
{
  const page = await ctx.newPage();
  await page.goto('https://www.linkedin.com/jobs/search/?currentJobId=123&keywords=backend');
  const btn = page.locator('#aligncv-capture');
  ok('linkedin: the button is on the page', await btn.count() === 1);
  const opened = ctx.waitForEvent('page', { timeout: 15000 }).catch(() => null);
  if (await btn.count()) await btn.click();
  const app = await opened;
  ok('linkedin: AlignCV opened', !!app);
  if (app) {
    const r = await intake(app);
    ok('linkedin: the description came across', r.text.includes('own latency and cache'));
    ok('linkedin: the title came across',       r.text.includes('Backend Engineer'));
    ok('linkedin: the list left behind',        !r.text.includes('Getir') && !r.text.includes('Trendyol'));
    ok('linkedin: the sidebar left behind',     !r.text.includes('Peak') && !r.text.includes('Try Premium'));
    ok('linkedin: canonical link',              r.link === 'https://www.linkedin.com/jobs/view/123/');
    ok('linkedin: fragment cleared',            r.hash === '');
    await app.close();
  }
  await page.close();
}

// 2b. LinkedIn changes pages without a load; the button follows.
{
  const page = await ctx.newPage();
  await page.goto('https://www.linkedin.com/feed/');
  const btn = page.locator('#aligncv-capture');
  ok('linkedin: hidden off job pages', !(await btn.isVisible()));
  await page.evaluate(() => history.pushState(null, '', '/jobs/view/456/'));
  await page.waitForTimeout(300);
  ok('linkedin: shown after in-page navigation to a job', await btn.isVisible());
  await page.close();
}

// 3. Any other site: the toolbar button (a test cannot click the toolbar, so the worker's own
//    handler is called) takes the main content.
await ctx.route('https://jobs.example.com/**', r => r.fulfill({ status: 200, contentType: 'text/html', body: `
  <html><body><nav>Careers home</nav><main><h1>Mobile Game Developer</h1>
  <p>Peak is hiring a Unity developer to build live-ops tooling for Toon Blast.</p></main>
  <footer>Privacy</footer></body></html>` }));
{
  const page = await ctx.newPage();
  await page.goto('https://jobs.example.com/x');
  const worker = ctx.serviceWorkers()[0] || await ctx.waitForEvent('serviceworker', { timeout: 5000 }).catch(() => null);
  ok('toolbar: no button outside LinkedIn', await page.locator('#aligncv-capture').count() === 0);
  const opened = ctx.waitForEvent('page', { timeout: 15000 }).catch(() => null);
  if (worker) await worker.evaluate(async () => {
    const [tab] = await chrome.tabs.query({ url: 'https://jobs.example.com/*' });
    await capture(tab);
  });
  const app = await opened;
  ok('toolbar: AlignCV opened', !!app);
  if (app) {
    const r = await intake(app);
    ok('toolbar: the posting came across', r.text.includes('live-ops tooling'));
    ok('toolbar: page chrome left behind', !r.text.includes('Careers home') && !r.text.includes('Privacy'));
    ok('toolbar: the link came across',    r.link === 'https://jobs.example.com/x');
  }
}

await ctx.close();
rmSync(EXT, { recursive: true, force: true });
let bad = 0;
for (const [n, p] of results) { if (!p) bad++; console.log((p ? '  ok   ' : '  FAIL ') + n); }
console.log(bad ? `\n${bad} of ${results.length} FAILED` : `\nall ${results.length} passed`);
process.exit(bad ? 1 : 0);
