// The Prep tab of one application, against a running app on :8077. Reads only.
//   node tests/prep_shot.mjs <company> <slug> out.png [light|dark]
import { chromium } from 'playwright';
const [company, slug, out, scheme = 'light'] = process.argv.slice(2);
const b = await chromium.launch();
const p = await b.newPage({ viewport: { width: 1920, height: 1080 }, colorScheme: scheme });
const errors = [];
p.on('pageerror', e => errors.push(String(e)));
await p.goto('http://127.0.0.1:8077');
await p.waitForSelector('[data-t=company]');
await p.evaluate(([c, s]) => openApp(c, s), [company, slug]);
await p.waitForSelector('#tab-prep');
await p.click('#tab-prep');
await p.waitForTimeout(300);
await p.screenshot({ path: out });
console.log(errors.length ? errors.join('\n') : 'no page errors');
await b.close();
