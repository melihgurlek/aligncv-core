// Browser checks against a running app.  node tests/ui_check.mjs
// Needs: npm i --no-save playwright && npx playwright install chromium, a server on :8077,
// and at least one application. The bank PUT and the draft POST are intercepted, so it never writes.
import { chromium } from 'playwright';

const BASE = process.env.BASE || 'http://127.0.0.1:8077';   // BASE=... to check a second server
const results = [];
const ok = (name, cond) => results.push([name, !!cond]);
// Wrap a sequence of interactions. A throw inside becomes one named failure instead of
// aborting the run, so a broken click no longer blinds you to everything after it.
let reported = false;
function report() {
  if (reported) return;
  reported = true;
  let bad = 0;
  for (const [name, pass] of results) { if (!pass) bad++; console.log((pass ? '  ok   ' : '  FAIL ') + name); }
  if (errors.length) console.log('\n' + errors.join('\n'));
  console.log(bad ? `\n${bad} of ${results.length} FAILED` : `\nall ${results.length} passed`);
}
process.on('exit', report);
process.on('uncaughtException', e => {
  console.log(`\n  STOPPED after ${results.length} checks: ${String(e).split('\n')[0]}`);
  process.exit(1);
});

const step = async (name, fn) => {
  try { await fn(); }
  catch (e) { results.push([`${name} (${String(e).split('\n')[0].slice(0, 70)})`, false]); }
};

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
page.setDefaultTimeout(8000);
const errors = [];
page.on('pageerror', e => errors.push(String(e)));
page.on('console', m => m.type() === 'error' && errors.push(m.text()));

let sentBank = null;
await page.route('**/api/bank', async route => {
  if (route.request().method() !== 'PUT') return route.continue();
  sentBank = route.request().postDataJSON();
  await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(sentBank) });
});
await page.route('**/api/apps/**', async route => {              // checks must never mutate real data
  const m = route.request().method();
  if (m === 'GET') return route.continue();
  await route.fulfill({ status: 500, contentType: 'application/json',
                        body: JSON.stringify({ detail: 'blocked by ui_check' }) });
});
await page.route('**/api/apps', route => route.fulfill({ status: 204 })); // block keyboard-triggered creation too
await page.route('**/api/bank/draft', route => route.fulfill({
  status: 200, contentType: 'application/json',
  body: JSON.stringify({
    item: { kind:'project', id:'nightlybatch', name:'Nightly Batch', subtitle:'Export batcher',
            context:'Personal', link:'', tech:['Go'],
            bullets:['Built a Go CLI that batches nightly exports using worker pools.'] },
    missing: ['When you built it.'],
  }),
}));

await page.goto(BASE + '/', { waitUntil: 'networkidle' });
await page.waitForTimeout(900);
const t = sel => page.locator(sel);
// The expectations below follow whatever bank and first application are loaded, not fixed counts:
// pinned to September's bank they failed as soon as the bank grew.
const live = await page.evaluate(() => ({
  role: S.st?.role || '', reasons: (S.st?.reasons || []).length,
  labels: ['experience','projects'].flatMap(k => (S.bank[k] || []).map(i => i.org || i.name)),
  cards: (S.bank.education || []).length + (S.bank.experience || []).length + (S.bank.projects || []).length
         + Object.keys(S.bank.skills || {}).length,
  projects: (S.bank.projects || []).length, rules: (S.bank.never_claim || []).length,
  hardUnmet: (S.st?.fit?.hard_unmet || []).length,
}));
const namesASource = text => text === null ? false : live.labels.some(l => text.startsWith(l)) || /unchanged/.test(text);

/* --- the working view --- */
ok('company listed in the sidebar',      await t('[data-t=company]').count() > 0);
ok('application listed under it',        await t('[data-t=app]').count() > 0);
ok('role shown in the top bar',          !!live.role && (await page.locator('#top').innerText()).includes(live.role));
ok('readiness stated in words',          /Ready to send|to review/.test(await page.locator('#top').innerText()));
ok('resume rendered in an iframe',       await t('#doc iframe').count() === 1);
ok('navigation collapses to a rail',      await t('#navtoggle').count() === 1);
ok('review is the default surface',       (await t('#tabs button').allInnerTexts()).join(',') === 'Review,Edit,Fit,Prep,Posting,Company');
ok('review items are concise',            await t('[data-t=review-item]').count() > 0 &&
                                             await t('[data-t=review-item]').count() <= 5);
ok('the document remains the hero',       await t('#doc').evaluate(e => e.clientWidth > 600));
const reviewText = await t('#body').innerText();
ok('review reports rewritten claims',    /rewritten|reworded/i.test(reviewText));
ok('review routes into editing',         await t('[data-t=review-item][data-tab=resume]').count() > 0);

/* A name the sources never mention is the one invention the validators cannot catch: the
   vocabulary they check is built from the bank, so a tool the bank has never heard of is
   not in it to be recognised. This warns instead, which is why a shortened name must not
   trip it - a false alarm a person has to dismiss every time is a warning nobody reads. */
const names = await page.evaluate(() => {
  const bullets = selectedBullets();
  const pg = bullets.find(x => /PostgreSQL/i.test(originalOf(x))) || bullets[0];
  return {
    honest: bullets.flatMap(unbackedNames),
    invented: unbackedNames({ ...pg, text: pg.text.replace(/\.$/, '') + ' using Kafka.' }),
    shortened: unbackedNames({ ...pg, text: 'Built a queue on Postgres.' }),
  };
});
ok('an honest draft raises no name flags', names.honest.length === 0);
ok('a tool the sources never name is flagged', names.invented.includes('Kafka'));
ok('an abbreviated name is not flagged',  !names.shortened.includes('Postgres'));
const unsafeProof = await page.evaluate(() => {
  const bullet = S.st.selection.experience[0].bullets[0], sources = bullet.sources;
  bullet.sources = ['missing.source'];
  S.tab = 'review'; paintRail();
  const text = document.querySelector('#body').innerText;
  bullet.sources = sources;
  return text;
});
ok('unsupported claims never show verified proof', unsafeProof.includes('claim needs a source') &&
                                                    !unsafeProof.includes('Every selected claim has a traceable source'));
await t('#tab-review').focus();
await page.keyboard.press('ArrowRight');
ok('tabs support arrow-key navigation', await t('#tab-resume').evaluate(e =>
  document.activeElement === e && e.getAttribute('aria-selected') === 'true'));
await page.locator('#tabs button', { hasText: 'Edit' }).click();
await page.waitForTimeout(100);
ok('points rendered in the rail',        await t('[data-t=point]').count() >= 5);
ok('every point carries a citation',     await t('[data-t=citation]').count() === await t('[data-t=point]').count());
ok('citations name their source',        namesASource(await t('[data-t=citation]').first().innerText()));
ok('no unbacked points in the sample',   !(await page.locator('#body').innerText()).includes('Not backed by'));

/* the signature: a reworded point hides its original until asked */
ok('reworded points are flagged',        await page.locator('[data-t=citation]', { hasText: 'reworded' }).count() > 0);
const pointWithDrift = t('[data-t=point]').filter({ hasText: 'reworded' }).first();
ok('the source is named first',          namesASource(await pointWithDrift.locator('[data-t=citation]').innerText()));
ok('original hidden by default',         await pointWithDrift.locator('p.hidden').count() === 1);
ok('the reveal is hidden until hover',   await pointWithDrift.getByText('original', { exact: true }).evaluate(e => getComputedStyle(e).opacity) === '0');
await pointWithDrift.hover();
await pointWithDrift.getByText('original', { exact: true }).click();
await page.waitForTimeout(150);
ok('original revealed on request',       await pointWithDrift.locator('p.hidden').count() === 0);
ok('every point has a margin rule',      await t('[data-t=point] > span.w-\\[3px\\]').count() === await t('[data-t=point]').count());

/* --- reasoning and the ask bar --- */
ok('reason cards shown',                 live.reasons >= 3 && await t('[data-t=reason]').count() === live.reasons);
ok('a reason explains a cut',            (await t('[data-t=reason]').allInnerTexts()).some(x => /cut/i.test(x)));
ok('first draft teaches the command bar', await t('[data-t=suggestion]').count() === 4);
ok('ask field is a real input',          await t('#askin').count() === 1);
await t('#askin').focus();
await page.waitForTimeout(100);
ok('suggestions remain clickable on focus', await t('[data-t=suggestion]').count() === 4);
// accessible name, not text content: proves the Material icon ligatures are aria-hidden
ok('send button is named "Send"',        await page.getByRole('button', { name: 'Send', exact: true }).count() === 1);
ok('icon ligatures not read aloud',      await page.getByRole('button', { name: /arrow_upward|refresh|mail/ }).count() === 0);
ok('conversation toggle present',        await t('#hist').count() === 1);
ok('the PDF can be taken away',          await page.getByRole('link', { name: 'Download PDF' }).count() === 1);
ok('download link is a real download',   await page.getByRole('link', { name: 'Download PDF' }).getAttribute('download') !== null);
ok('the original posting is one click away', /^https?:\/\//.test(await t('#top [data-t=posting-link]').getAttribute('href') || '')
                                         && await t('#top [data-t=posting-link]').getAttribute('target') === '_blank');
ok('exactly one h1',                     await t('h1').count() === 1);
ok('PDF preview is not a tab stop',      await t('#doc iframe').getAttribute('tabindex') === '-1');
ok('sidebar summarises the bank',        (await t('#banksummary').innerText()).includes('rules it must obey'));

/* --- the fit verdict --- */
await page.locator('#tabs button', { hasText: 'Fit' }).click();
await page.waitForTimeout(300);
const fitText = await t('#body').innerText();
ok('fit is stated as a count',           /\d+ (met, \d+ partial )?of \d+ requirements/.test(fitText));
ok('fit reports no percentage',          !fitText.includes('%') || !/\d+% fit/.test(fitText));
ok('each requirement carries evidence',  (await t('#body p.text-muted').count()) > 3);
ok('unmet requirements are marked',      !live.hardUnmet || fitText.includes('they require this'));
await page.locator('#tabs button', { hasText: 'Edit' }).click();
await page.waitForTimeout(200);
/* --- your content --- */
await t('#bankbtn').click();
await page.waitForTimeout(400);
ok('content view opens',                 await t('#scrim').isVisible());
ok('titled Your content',                (await t('#modal h2').innerText()) === 'Your content');
const cards = await t('[data-t=bankcard]').count();
ok('every bank entry listed',            cards === live.cards);   // schools + jobs + projects + skill groups
const tags = await t('[data-t=banktag]').allInnerTexts();
ok('marks what is used here',            tags.includes('In this resume'));
ok('marks what is not used',             tags.includes('Not used here'));
ok('never-claim rules listed',           await t('[data-t=rule]').count() === live.rules);

/* used and unused entries must differ in kind, not just in opacity */
const usedCard   = t('[data-t=bankcard]').filter({ has: page.locator('[data-t=banktag]', { hasText: 'In this resume' }) }).first();
const unusedCard = t('[data-t=bankcard]').filter({ has: page.locator('[data-t=banktag]', { hasText: 'Not used here' }) }).first();
const styleOf = (loc, prop) => loc.evaluate((e, p) => getComputedStyle(e)[p], prop);
const bgUsed = await styleOf(usedCard, 'backgroundColor');
const bgUnused = await styleOf(unusedCard, 'backgroundColor');
ok('used and unused differ in fill',     bgUsed !== bgUnused);
ok('used entries are raised paper',      (await styleOf(usedCard, 'boxShadow')).includes('rgba'));
ok('unused entries are not raised',      !(await styleOf(unusedCard, 'boxShadow')).includes('rgba'));
// both carry a spine so their text aligns down the column; only the used one is coloured
ok('used entries carry a coloured spine', await usedCard.locator('span.absolute').evaluate(e => getComputedStyle(e).backgroundColor) !== 'rgba(0, 0, 0, 0)');
ok('the unused spine is invisible',       await unusedCard.locator('span.absolute').evaluate(e => getComputedStyle(e).backgroundColor) === 'rgba(0, 0, 0, 0)');
ok('sections state their size',          (await t('#modal').innerText()).includes(`${live.projects} entries`));
ok('save starts disabled',               await t('#banksave').isDisabled());
ok('inline fields size to content',      !(await t('#modal').innerText()).includes('Engineerinç'));
ok('dates read as text, not LaTeX',      !(await t('#modal').innerText()).includes(' -- '));

/* free-text capture */
await t('[data-t=capture]').fill('built a go cli for nightly exports');
await page.getByRole('button', { name: 'Draft an entry' }).click();
await page.waitForTimeout(500);
const fresh = t('.fresh').first();
ok('free text drafts an entry',          await fresh.count() === 1);
ok('drafted entry keeps its point',      (await fresh.innerText()).includes('Built a Go CLI'));
ok('gaps are asked, never guessed',      (await fresh.locator('[data-t=missing]').innerText()).includes('When you built it.'));
ok('drafting enables save',              !(await t('#banksave').isDisabled()));

await t('#banksave').click();
await page.waitForTimeout(500);
ok('save sends the whole bank',          !!sentBank);
ok('new entry got an id',                sentBank && sentBank.projects.some(p => p.id === 'nightlybatch'));
ok('nothing else was lost',              sentBank && sentBank.experience.length === 3 &&
   ['radar','lexiconweaver','ford','neuro','moot','nycbike'].every(id => sentBank.projects.some(p => p.id === id)));
const drafted = sentBank && sentBank.projects.find(p => p.id === 'nightlybatch');
ok('ui-only fields stripped',            drafted && !('_missing' in drafted) && !('kind' in drafted));

/* --- a new point must not be typed into an existing one --- */
const jobCard = t('[data-t=bankcard]').nth(2);
const firstPointBefore = await jobCard.locator('.pt').first().innerText();
await jobCard.getByRole('button', { name: 'Add a point' }).click();
await page.waitForTimeout(250);
await page.keyboard.type('A BRAND NEW POINT');
await page.waitForTimeout(200);
ok('typing lands in the new point',      (await jobCard.locator('.pt').first().innerText()) === firstPointBefore);
ok('the new point received the text',    (await jobCard.locator('.pt').last().innerText()).includes('A BRAND NEW POINT'));

/* --- unsaved work survives an Escape --- */
await page.keyboard.press('Escape');
await page.waitForTimeout(250);
ok('escape does not discard unsaved work', await t('#scrim').isVisible());
ok('it offers an explicit discard',        await t('#bankdiscard').count() === 1);
await t('#bankdiscard').click();
await page.waitForTimeout(250);
ok('discard closes it',                    !(await t('#scrim').isVisible()));

/* --- the cover letter reopens, copies, downloads and shows its flags --- */
await step('cover letter', async () => {
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin: BASE });
  const letterPosts = [];
  page.on('request', r => r.url().endsWith('/cover-letter') && r.method() === 'POST' && letterPosts.push(r.url()));
  await page.evaluate(() => {
    S.letter = { made: new Date().toISOString(), text: 'Hello,\n\nI cut latency by **947 ms** at Orbita.\n\nThanks',
                 flags: [{ kind: 'number', text: '947', context: 'I cut latency by **947 ms** at Orbita.' }] };
    paintTop();
  });
  await t('#top [aria-label="Write cover letter"]').click();
  await page.waitForTimeout(200);
  ok('a saved letter opens without a model call', letterPosts.length === 0 && (await t('#modal h2').innerText()) === 'Cover letter');
  ok('the letter is editable in place',      (await t('#lettertext').inputValue()).includes('947 ms'));
  ok('unbacked figures are shown, not dropped', await t('[data-t=letter-flag]').count() === 1 &&
                                               (await t('[data-t=letter-flags]').innerText()).includes('947'));
  await t('[data-t=letter-copy]').click();
  await page.waitForTimeout(150);
  ok('copy gives plain text',                (await page.evaluate(() => navigator.clipboard.readText())).includes('by 947 ms at'));
  const [file] = await Promise.all([page.waitForEvent('download'), t('[data-t=letter-txt]').click()]);
  ok('downloads are named like the PDF',     file.suggestedFilename().endsWith('cover letter.txt'));
  await t('#lettertext').fill('Hello again.');
  ok('an edit enables saving',               await t('#lettersave').isEnabled());
  await page.keyboard.press('Escape');
  await page.waitForTimeout(200);
  ok('escape keeps an unsaved letter',       await t('#scrim').isVisible() && await t('#bankdiscard').count() === 1);
  await t('#bankdiscard').click();
  await page.waitForTimeout(200);
  await page.evaluate(() => { S.letter = null; });
});

/* --- company notes survive a tab switch --- */
await page.locator('#tabs button', { hasText: 'Company' }).click();
await page.waitForTimeout(200);
await t('#body textarea').fill('Phone screen: they care about queue depth.');
await page.locator('#tabs button', { hasText: 'Posting' }).click();
await page.waitForTimeout(150);
await page.locator('#tabs button', { hasText: 'Company' }).click();
await page.waitForTimeout(200);
ok('unsaved notes survive a tab switch', (await t('#body textarea').inputValue()).includes('queue depth'));
ok('unsaved notes are marked as such',   (await t('#body').innerText()).includes('Not saved yet'));

/* --- the point editor has a focus ring --- */
await page.locator('#tabs button', { hasText: 'Edit' }).click();
await page.waitForTimeout(200);
await t('[data-t=point] .pt').first().click();
await page.waitForTimeout(150);
const ring = await t('[data-t=point] .pt').first().evaluate(e => getComputedStyle(e).outlineWidth);
ok('the editing surface shows focus',    ring !== '0px');

/* --- the intake form reads the posting for you --- */
await page.route('**/api/posting/read', r => r.fulfill({ status:200, contentType:'application/json',
  body: JSON.stringify({ company:'Orbita', role:'Backend Engineer' }) }));
if (await t('#scrim').isVisible()) await t('#modalx').click();   // already closed by the discard step
await t('#newbtn').click();
await page.waitForTimeout(300);
const jdBox = t('[data-t=intake] textarea');
await jdBox.fill('Orbita is hiring a Backend Engineer in Istanbul. '.repeat(6));
await jdBox.blur();
await page.waitForTimeout(500);
const inputs = t('[data-t=intake] input');
ok('company filled from the posting',    (await inputs.nth(0).inputValue()) === 'Orbita');
ok('role filled from the posting',       (await inputs.nth(1).inputValue()) === 'Backend Engineer');

/* anything typed by hand must survive */
await inputs.nth(0).fill('My Own Company');
await jdBox.fill('A different posting entirely. '.repeat(12));
await jdBox.blur();
await page.waitForTimeout(500);
ok('a typed company is never overwritten', (await inputs.nth(0).inputValue()) === 'My Own Company');
await jdBox.focus();
// posting, company, role, link, then the fit check, then the build
for (let i = 0; i < 5; i++) await page.keyboard.press('Tab');
ok('intake can reach its action by keyboard', await t('[data-t=build]').evaluate(e =>
  document.activeElement === e && e.textContent.includes('Build tailored')));
await page.keyboard.press('Enter');
await page.waitForTimeout(200);
ok('keyboard submit preserves the draft on failure', await t('#err').isVisible() &&
  (await inputs.nth(0).inputValue()) === 'My Own Company' && (await jdBox.inputValue()).length > 0);
await t('#errx').click();

/* The drawer is pinned open from 1440px and is an overlay below it, so a blind toggle click
   would close it on a wide screen. Open it only when it is actually closed. */
const openNav = async () => {
  if ((await t('#navtoggle').getAttribute('aria-expanded')) !== 'true') await t('#navtoggle').click();
  await page.waitForTimeout(250);
};

/* --- responsive shell --- */
await step('open navigation', openNav);
ok('wide screen keeps navigation open',   await t('#navdrawer').isVisible() &&
                                          (await t('#navtoggle').getAttribute('aria-expanded')) === 'true');
await step('select an application', () => t('[data-t=app]').first().click());
await page.waitForTimeout(300);
// The whole point of pinning: choosing an application must not collapse the tree under you.
ok('choosing an app keeps it open',       (await t('#navtoggle').getAttribute('aria-expanded')) === 'true');
ok('pinned drawer does not cover the pdf', await page.evaluate(() => {
  const d = document.querySelector('#navdrawer').getBoundingClientRect();
  const f = document.querySelector('#doc iframe');
  return !f || d.right <= f.getBoundingClientRect().left + 1;
}));
await page.setViewportSize({ width: 1280, height: 800 });
await page.waitForTimeout(150);
ok('1280 layout has no page overflow',    await page.evaluate(() => document.documentElement.scrollWidth === innerWidth));
ok('document and review share 1280px',    await t('#doc').isVisible() && await t('#body').isVisible());

await page.setViewportSize({ width: 1100, height: 800 });
await page.waitForTimeout(250);
ok('narrow screen returns it to a drawer', (await t('#navtoggle').getAttribute('aria-expanded')) === 'false');
const compactNav = await t('#sidebar').boundingBox(), compactDoc = await t('#doc').boundingBox();
ok('compact navigation never covers document', compactNav.y + compactNav.height <= compactDoc.y ||
                                                compactNav.x + compactNav.width <= compactDoc.x);

await page.setViewportSize({ width: 390, height: 844 });
await page.waitForTimeout(150);
ok('mobile mode switch is visible',       await t('#modebar').isVisible());
await t('#modebar button[data-surface=review]').click();
ok('mobile review replaces document',     await t('#body').isVisible() && !(await t('#doc').isVisible()));
ok('mobile has no page overflow',         await page.evaluate(() => document.documentElement.scrollWidth === innerWidth));

await t('#navtoggle').focus();
await page.keyboard.press('Enter');
const drawer = t('#navdrawer');
ok('open drawer enters accessibility tree', await drawer.getAttribute('aria-hidden') === 'false' &&
                                              !(await drawer.getAttribute('inert')));
const drawerText = await drawer.innerText();
ok('mobile drawer keeps primary actions', ['New application','Your content','Status','Provider','Write cover letter','Rebuild PDF']
  .every(label => drawerText.includes(label)));
await page.keyboard.press('Escape');
ok('closed drawer leaves accessibility tree', await drawer.getAttribute('aria-hidden') === 'true' &&
                                                await drawer.getAttribute('inert') !== null);
ok('drawer returns keyboard focus',       await t('#navtoggle').evaluate(e => document.activeElement === e));

await page.locator('#tabs button', { hasText:'Edit' }).click();
const removeBox = await t('button[aria-label=Remove]').first().boundingBox();
ok('mobile remove actions are touchable', removeBox.width >= 40 && removeBox.height >= 40 &&
                                           await t('button[aria-label=Remove]').first().evaluate(e => getComputedStyle(e).opacity === '1'));
await page.evaluate(() => document.querySelector('#err').classList.remove('hidden'));
const dismissBox = await t('#errx').boundingBox();
ok('mobile dismiss action is touchable', dismissBox.width >= 40 && dismissBox.height >= 40);
await t('#errx').click();

await page.emulateMedia({ colorScheme:'dark' });
const contrast = await page.getByRole('link', { name:'Download PDF' }).evaluate(e => {
  const parse = value => value.match(/\d+/g).slice(0,3).map(Number).map(x => x / 255)
    .map(x => x <= .04045 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4);
  const lum = rgb => .2126 * rgb[0] + .7152 * rgb[1] + .0722 * rgb[2];
  const style = getComputedStyle(e), a = lum(parse(style.color)), b = lum(parse(style.backgroundColor));
  return (Math.max(a,b) + .05) / (Math.min(a,b) + .05);
});
ok('dark primary actions keep contrast', contrast >= 4.5);

await step('open navigation for intake', openNav);
await step('new application from drawer', () => t('#drawernew').click());
await page.waitForTimeout(100);
ok('intake cannot switch to a blank review', !(await t('#modebar').isVisible()) && await t('#doc').isVisible() &&
                                               await t('[data-t=intake]').count() === 1);

await page.emulateMedia({ reducedMotion:'reduce' });
ok('reduced motion disables shimmer',     await page.locator('.shimmer').evaluate(e =>
  getComputedStyle(e, '::after').animationName === 'none'));

/* --- nothing threw --- */
ok('no page errors',                     errors.length === 0);

await browser.close();
report();
process.exit(results.some(([, pass]) => !pass) ? 1 : 0);
