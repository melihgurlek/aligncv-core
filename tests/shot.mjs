// Screenshot the running app.  node tests/shot.mjs <out.png> [action]
// action: "bank" opens content, "chat" expands conversation, "new" opens intake, "nav" opens applications.
import { chromium } from 'playwright';
const [out = 'shot.png', action = '', scheme = 'light'] = process.argv.slice(2);
const b = await chromium.launch();
const [width, height] = (process.argv[5] || '1920x1080').split('x').map(Number);
const p = await b.newPage({ viewport: { width, height }, deviceScaleFactor: 1, colorScheme: scheme });
const errs = [];
p.on('pageerror', e => errs.push(String(e)));
p.on('console', m => m.type() === 'error' && errs.push(m.text()));
await p.goto('http://127.0.0.1:8077/', { waitUntil: 'networkidle' });
await p.waitForTimeout(1200);
if (action === 'bank') { await p.click('#bankbtn'); await p.waitForTimeout(700); }
if (action === 'chat') { await p.click('#hist'); await p.waitForTimeout(500); }
if (action === 'new')  { await p.click('#newbtn'); await p.waitForTimeout(500); }
if (action === 'nav')  { await p.click('#navtoggle'); await p.waitForTimeout(300); }
await p.screenshot({ path: out });
await b.close();
console.log(errs.length ? 'page errors:\n' + errs.join('\n') : 'no page errors');
