/* UI shell behaviour in a real browser (v1.15.0): routing, settings groups, theme switch,
   tab bar. Optional, like tests/test_browser.py: skips cleanly (exit 0) unless a running
   instance and Playwright are available, and is never run in CI.

       npm i playwright-core
       VIDSHELF_URL=http://localhost:5000 VIDSHELF_PASSWORD=...        [CHROMIUM_PATH=/path/to/chrome] node tests/test_ui_shell.js

   Assumes an instance whose music folder has at least one artist, as a fresh install does
   not need; the Settings and routing checks only need a logged-in session. */
const URL_BASE = (process.env.VIDSHELF_URL || '').replace(/\/$/, '');
const PASSWORD = process.env.VIDSHELF_PASSWORD || '';
let playwright;
try { playwright = require('playwright-core'); } catch (e) { /* handled below */ }
if (!URL_BASE || !PASSWORD || !playwright) {
  console.log('SKIP  ui shell tests: set VIDSHELF_URL and VIDSHELF_PASSWORD and install playwright-core');
  process.exit(0);
}
const { chromium } = playwright;
const assert = require('assert');
(async () => {
  const browser = await chromium.launch(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {});
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, colorScheme: 'dark' });
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const results = [];
  const check = async (name, fn) => { try { await fn(); results.push('ok   ' + name); } catch (e) { results.push('FAIL ' + name + ': ' + e.message); } };

  await page.goto(URL_BASE + '/login');
  await page.fill('input[name=username]', 'admin');
  await page.fill('input[name=password]', PASSWORD);
  await Promise.all([page.waitForNavigation(), page.click('button[type=submit]')]);
  await page.waitForTimeout(1200);
  const visiblePage = () => page.evaluate(() => [...document.querySelectorAll('.page')].filter(p => p.style.display !== 'none' && getComputedStyle(p).display !== 'none').map(p => p.id));

  await check('lands on the overview', async () => assert.deepStrictEqual(await visiblePage(), ['page-dashboard']));
  await check('sidebar click routes and writes the hash', async () => {
    await page.click('.sidebar-nav a[data-page=artists]');
    assert.strictEqual(await page.evaluate(() => location.hash), '#artists');
    assert.deepStrictEqual(await visiblePage(), ['page-artists']);
  });
  await check('hash navigation (back/bookmark) routes', async () => {
    await page.evaluate(() => { location.hash = 'channels'; });
    await page.waitForTimeout(300);
    assert.deepStrictEqual(await visiblePage(), ['page-channels']);
  });
  await check('settings deep link opens the right group and only that group', async () => {
    await page.evaluate(() => { location.hash = 'settings/maintenance'; });
    await page.waitForTimeout(400);
    const shown = await page.evaluate(() => [...document.querySelectorAll('#page-settings [data-settings-group]')]
      .filter(s => getComputedStyle(s).display !== 'none').map(s => s.dataset.settingsGroup));
    assert.ok(shown.length === 3 && shown.every(g => g === 'maintenance'), JSON.stringify(shown));
  });
  await check('every settings section belongs to a group', async () => {
    const n = await page.evaluate(() => document.querySelectorAll('#page-settings .section:not([data-settings-group])').length);
    assert.strictEqual(n, 0);
  });
  await check('switching group updates the hash and the nav', async () => {
    await page.click('#settings-nav [data-group=system]');
    assert.strictEqual(await page.evaluate(() => location.hash), '#settings/system');
    assert.strictEqual(await page.evaluate(() => document.querySelector('#settings-nav .active').dataset.group), 'system');
  });
  await check('theme switch pins light, persists across reload, and system clears it', async () => {
    await page.click('[data-theme-choice=light]');
    assert.strictEqual(await page.evaluate(() => document.documentElement.dataset.theme), 'light');
    await page.reload(); await page.waitForTimeout(500);
    assert.strictEqual(await page.evaluate(() => document.documentElement.dataset.theme), 'light');
    const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
    assert.strictEqual(bg, 'rgb(241, 242, 247)');
    await page.click('[data-theme-choice=system]');
    assert.strictEqual(await page.evaluate(() => document.documentElement.dataset.theme || ''), '');
    assert.strictEqual(await page.evaluate(() => localStorage.getItem('vidshelf-theme')), null);
  });
  await check('create collection opens its modal and keeps the page behind it', async () => {
    await page.evaluate(() => { location.hash = 'artists'; });
    await page.waitForTimeout(300);
    await page.click('#create-collection-link');
    await page.waitForTimeout(400);
    assert.ok(await page.evaluate(() => document.getElementById('collection-modal').classList.contains('active')));
    assert.deepStrictEqual(await visiblePage(), ['page-artists']);
    await page.keyboard.press('Escape');
  });
  await check('toast shows a type icon and no duplicate emoji', async () => {
    await page.evaluate(() => showToast('\u2705 Saved it', 'success'));
    const t = await page.evaluate(() => { const el = document.querySelector('.toast'); return { svg: !!el.querySelector('svg.toast-icon'), text: el.querySelector('span').textContent }; });
    assert.ok(t.svg); assert.strictEqual(t.text, 'Saved it');
  });
  await check('overview status endpoint feeds the strips', async () => {
    await page.evaluate(() => { location.hash = 'overview'; });
    await page.waitForTimeout(1500);
    const el = await page.evaluate(() => ({ activity: !document.getElementById('activity-line').hidden }));
    assert.ok(el.activity);
  });
  // phone
  await page.setViewportSize({ width: 390, height: 800 });
  await page.waitForTimeout(300);
  await check('phone: tab bar visible, hamburger hidden, no horizontal scroll', async () => {
    assert.ok(await page.isVisible('#tabbar'));
    assert.ok(!(await page.isVisible('#mobile-nav-toggle')));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
  });
  await check('phone: tab bar navigates and marks active', async () => {
    await page.click('#tabbar a[data-page=downloads]');
    await page.waitForTimeout(300);
    assert.deepStrictEqual(await visiblePage(), ['page-downloads']);
    assert.ok(await page.evaluate(() => document.querySelector('#tabbar a.active').dataset.page === 'downloads'));
  });
  await check('phone: More opens the drawer', async () => {
    await page.click('#tabbar button');
    await page.waitForTimeout(400);
    assert.ok(await page.evaluate(() => document.getElementById('sidebar').classList.contains('open')));
  });
  console.log(results.join('\n'));
  console.log('page errors:', JSON.stringify(errors));
  await browser.close();
  if (results.some(r => r.startsWith('FAIL')) || errors.length) process.exit(1);
})();
