// Optional browser regression suite. Run from the repository root with
// Playwright, Chromium and WebKit installed, and Keep's Python environment active.
// node tests/browser/loading.cjs   (set CHROME_CHANNEL=chrome for system Chrome)
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const {join} = require('node:path');
const {chromium, webkit} = require('playwright');

const pages = JSON.parse(execFileSync(process.env.PYTHON || 'python3',
  ['-B', join(__dirname, 'loading_pages.py')], {encoding:'utf8'}));
const origin = 'https://keep.test';
const dialog = '.title-details-dialog';
const rect = (page, selector) => page.locator(selector).boundingBox();
const scroll = page => page.evaluate(() => window.scrollY);
const frame = async page => ({
  bounds:await rect(page, dialog), close:await rect(page, '.details-close'),
  body:await rect(page, '.details-scroll'),
  title:(await rect(page, '.details-copy h2')).y, background:await scroll(page)
});

async function check(browser, width, height, theme, motion) {
  const page = await browser.newPage({viewport:{width, height}, colorScheme:theme, reducedMotion:motion});
  const errors = [];
  page.on('pageerror', error => errors.push(error));
  page.setDefaultTimeout(6000);
  const poster = Promise.withResolvers();
  let pending = Promise.withResolvers();
  // Pause each response independently. No sleeps or assumptions about service speed.
  const respond = async (body, status = 200) => {
    const route = await Promise.race([pending.promise, new Promise((_, reject) =>
      setTimeout(() => reject(new Error('No matching pending request')), 6000).unref())]);
    pending = Promise.withResolvers();
    await route.fulfill({body, status, contentType:'text/html'});
  };
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (url.origin !== origin) return route.abort();
    if (path.startsWith('/api/title-details/') || path === '/live' || path === '/preferences' ||
        path.endsWith('/seasons') || path === '/static/openapi.json' || path === '/api/leaving-criteria') {
      pending.resolve(route);
      return;
    }
    if (path.startsWith('/static/')) return route.fulfill({path:path.slice(1)});
    if (pages[path]) return route.fulfill({body:pages[path], contentType:'text/html'});
    if (path === '/poster/101' && new URL(route.request().frame().url()).pathname === '/') {
      poster.resolve(route);
      return;
    }
    if (route.request().resourceType() === 'image') {
      return path.endsWith('/201') ? route.abort() : route.fulfill({path:'static/keep-icon.svg'});
    }
    return route.fulfill({json:{state:'ready',dates:{},sizes:{},leaving:24,kept:24}});
  });
  const request = matcher => page.waitForRequest(req => matcher.test(req.url()));
  const afterEntrance = () => page.evaluate(() => Promise.all(document.querySelector('dialog[open]').getAnimations()
    .filter(a => a.effect.getTiming().iterations === 1).map(a => a.finished)));
  const open = async (kind, trigger) => {
    const button = page.locator('.card[data-kind="'+kind+'"] '+trigger).first();
    await button.evaluate(node => node.scrollIntoView({block:'center', behavior:'instant'}));
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const before = await scroll(page);
    await Promise.all([request(/view=core/), button.click()]);
    await page.waitForSelector('.loading-details');
    await afterEntrance();
    const initial = await frame(page);
    assert.equal(initial.background, before);
    const animation = await page.locator('.loading-details .loading-trace').evaluate(el => getComputedStyle(el).animationName);
    assert.equal(animation, motion === 'reduce' ? 'none' : 'loading-ink');
    return initial;
  };
  const close = async expected => {
    await page.locator('.details-close').click();
    await page.waitForFunction(() => !document.documentElement.classList.contains('title-details-open'));
    assert.equal(await scroll(page), expected.background);
    assert.equal(await page.evaluate(() => document.activeElement.hasAttribute('data-details-url')), true);
  };
  let leaving;
  try {
    for (const path of ['/', '/kept', '/library']) {
      await page.goto(origin + path, {waitUntil:'domcontentloaded'});
      if (path === '/') {
        const wrap = page.locator('[data-plex-id="101"] .poster-wrap');
        await wrap.scrollIntoViewIfNeeded();
        await page.waitForSelector('[data-plex-id="101"] .poster-visible.poster-loading');
        const bounds = await wrap.boundingBox();
        const scan = await wrap.locator('.poster-placeholder').evaluate(node =>
          getComputedStyle(node, '::after').animationName);
        assert.equal(scan, motion === 'reduce' ? 'none' : 'loading-scan');
        await (await poster.promise).fulfill({path:'static/keep-icon.svg'});
        await page.waitForSelector('[data-plex-id="101"] .poster-loading', {state:'detached'});
        assert.deepEqual(await wrap.boundingBox(),bounds);
      }
      await page.waitForLoadState('load');
      const short = await open('Movie','.title-details-trigger');
      assert.equal(await page.locator('.details-actions button:disabled').count(),path === '/library' ? 0 : 1);
      await respond('unavailable',503);
      await page.waitForSelector('.details-status-retry');
      assert.deepEqual(await frame(page),short);
      await Promise.all([request(/view=core/), page.locator('.details-status-retry').click()]);
      await Promise.all([request(/\/live$/), respond(pages.movie)]);
      await page.waitForSelector('.loading-status');
      assert.equal(await page.locator('.details-actions button:disabled').count(),0);
      const synopsis = await rect(page,'.details-overview');
      await respond('unavailable',503);
      await page.waitForSelector('.details-status-retry');
      assert.deepEqual(await frame(page),short);
      await Promise.all([request(/\/live$/), page.locator('.details-status-retry').click()]);
      await respond(pages['/live']);
      await page.waitForSelector('.details-timeline');
      assert.deepEqual(await frame(page),short);
      assert.equal((await rect(page,'.details-overview')).y,synopsis.y);
      await close(short);

      const long = await open('Series','.title-details-name');
      assert.deepEqual(long.bounds,short.bounds);
      await Promise.all([request(/\/live$/), respond(pages.tv)]);
      await respond(pages['/live']);
      await page.waitForSelector('.details-timeline');
      await page.locator('.details-season-disclosure summary').click();
      await page.locator('.details-seasons li').last().scrollIntoViewIfNeeded();
      assert.ok(await page.locator('.details-scroll').evaluate(el => el.scrollTop > 0));
      assert.equal(await page.locator('.details-poster').count(),0);
      assert.deepEqual(await frame(page),long);
      await close(long);
      if (path === '/') {
        // A quick status response without a countdown used to collapse an
        // invisible placeholder above the disclosure before its first paint.
        const series = await open('Series', '.title-details-trigger');
        await Promise.all([request(/\/live$/), respond(pages.unscheduled)]);
        const summary = '.details-season-disclosure summary';
        const pendingRow = await rect(page, summary);
        await respond(pages.facts);
        await page.waitForSelector('.details-live-status[aria-busy="false"]', {state:'attached'});
        assert.deepEqual(await rect(page, summary), pendingRow);
        assert.equal(await page.locator('.details-facts').count(), 1);
        await close(series);
        await page.evaluate(() => window.scrollTo({top: 0, behavior: 'instant'}));
        leaving = await rect(page, '#media-search');
        const firstLink = await rect(page, '.section-nav a:first-child');
        await page.locator('#media-search').fill('Movies');
        assert.ok(await page.locator('.section-nav').isHidden());
        assert.equal((await rect(page, '#media-search')).x, firstLink.x);
        await page.locator('#search-clear').click();
        assert.deepEqual(await rect(page, '.section-nav a:first-child'), firstLink);
      }
    }
    await page.locator('.account-toggle').click();
    await page.locator('#preferences-open').click();
    await page.waitForSelector('.loading-preferences');
    await afterEntrance();
    const preferences = await rect(page, '#preferences-dialog');
    await respond('unavailable', 503);
    await page.locator('#preferences-content .dialog-retry').click();
    await page.waitForSelector('.loading-preferences');
    await respond(pages['/preferences?fragment=1']);
    await page.waitForSelector('#preferences-content form');
    await afterEntrance();
    assert.deepEqual(await rect(page, '#preferences-dialog'), preferences);
    await page.locator('#preferences-dialog .welcome-close').click();

    await page.locator('.season-manage-button').first().click();
    await page.waitForSelector('.loading-seasons');
    await afterEntrance();
    const seasons = await rect(page, '#season-dialog');
    await respond(JSON.stringify({seasons:[{number:1, episodes:3, size:'1 GB', bytes:2**30}], token:'sample'}));
    await page.waitForSelector('.season-option');
    assert.deepEqual(await rect(page, '#season-dialog'), seasons);
    await page.locator('.season-close').click();

    await page.goto(origin + '/settings/api-reference');
    await page.waitForSelector('.loading-endpoints');
    await respond('unavailable', 503);
    await page.locator('#api-load-retry').click();
    await page.waitForSelector('.loading-endpoints');
    await respond(JSON.stringify({openapi:'3.1.0', paths:{'/sample':{get:{summary:'Example'}}}}));
    await page.waitForSelector('.api-operation');
    assert.equal(await page.locator('.loading-endpoints').isVisible(),false);
    await page.goBack();
    await page.waitForSelector('.card');
    assert.equal(await page.locator('.navigation-pending,.loading-compact').count(),0);
    await page.goto(origin + '/help');
    await page.locator('#faq-why-leaving > summary').click();
    await page.waitForSelector('.loading-criteria');
    await respond(JSON.stringify([{name:'Movies',kind:'movie',paths:['Sample rule']}]));
    await page.waitForSelector('#faq-criteria details');
    assert.equal(await page.locator('.loading-criteria').count(),0);

    // Both pages use the same search width. The switch stays pinned as links disappear.
    await page.goto(origin + '/kept');
    const filters = async () => Promise.all(['[data-keep-scope="all"]', '[data-keep-scope="mine"]',
      '#media-search'].map(selector => rect(page, selector)));
    const initial = await filters();
    const shortcuts = await rect(page, '.section-nav');
    const [all, mine, search] = initial;
    assert.equal(search.width, leaving.width);
    assert.equal(search.height, leaving.height);
    const checkHidden = async () => {
      assert.ok(await page.locator('.section-nav').isHidden());
      const [left, right, expanded] = await filters();
      assert.deepEqual([left, right], [all, mine]);
      assert.equal(expanded.x, shortcuts.x);
      assert.equal(expanded.width, search.width);
    };
    assert.ok(shortcuts.x + shortcuts.width <= search.x || shortcuts.y + shortcuts.height <= search.y);
    if (width > 760) {
      assert.equal(search.y + search.height / 2, all.y + all.height / 2);
      assert.ok(search.x + search.width <= all.x && all.x + all.width <= mine.x);
    } else {
      assert.ok(search.y + search.height <= all.y);
    }
    assert.ok(await page.locator('.section-nav').isVisible());
    await page.locator('[data-keep-scope="mine"]').click();
    assert.ok(await page.locator('#browse-empty').isVisible());
    await checkHidden();
    await page.locator('[data-keep-scope="all"]').click();
    assert.deepEqual(await filters(), initial);
    await page.locator('#media-search').fill('Movies');
    await checkHidden();
    await page.locator('#media-search').fill('2026');
    assert.ok(await page.locator('.section-nav').isVisible());
    assert.deepEqual(await filters(), initial);

    // A delayed scroll-to-top after load used to undo history restoration.
    const saved = await page.evaluate(() => {
      window.scrollTo({top:560, behavior:'instant'});
      return window.scrollY;
    });
    assert.ok(saved > 0);
    await page.goto(origin + '/library');
    await page.goBack();
    await page.waitForFunction(y => Math.abs(scrollY - y) <= 1, saved);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.ok(Math.abs(await scroll(page) - saved) <= 1);
    assert.equal(await page.locator('#media-search').inputValue(), '2026');
    await page.goto(origin + '/settings/general');
    const copy = page.locator('#ka-current [data-copy]').first();
    await copy.scrollIntoViewIfNeeded();
    const address = await rect(page, '.keep-address');
    await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', {
      value:{writeText:async text => { window.copiedAddress = text; }}
    }));
    await copy.click();
    await copy.locator('.ka-check').waitFor();
    assert.equal(await page.evaluate(() => window.copiedAddress), 'http://keep.test:5000');
    assert.equal(await page.locator('#ka-current [role="status"]').first().textContent(), 'Address copied.');
    assert.deepEqual(await rect(page, '.keep-address'), address);
    assert.deepEqual(errors,[]);
    console.log(width,height,theme,motion,'Leaving, Kept and Library passed');
  } finally {
    await page.close();
  }
}

(async () => {
  for (const engine of [chromium,webkit]) {
    const browser = await engine.launch(engine === chromium ? {channel:process.env.CHROME_CHANNEL} : {});
    console.log(engine.name(),browser.version());
    try {
      for (const [width,height] of [[390,844],[1440,900],[320,568],[844,390]]) {
        await check(browser,width,height,'dark','no-preference');
        await check(browser,width,height,'light','reduce');
      }
    } finally {
      await browser.close();
    }
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
