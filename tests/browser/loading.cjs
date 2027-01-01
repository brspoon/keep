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
const waitForRoute = pending => Promise.race([pending.promise, new Promise((_, reject) =>
  setTimeout(() => reject(new Error('No matching pending request')), 6000).unref())]);
const frame = async page => ({
  bounds:await rect(page, dialog), close:await rect(page, '.details-close'),
  body:await rect(page, '.details-scroll'),
  title:(await rect(page, '.details-copy h2')).y, background:await scroll(page)
});

async function checkLibraryFeedback(page, width, motion) {
  // Hold both lookups so changing the sort and opening the sheet exercise real overlap.
  const forecast = Promise.withResolvers(), watch = Promise.withResolvers();
  await page.route('**/api/library/forecasts', route => forecast.resolve(route), {times:1});
  await page.route('**/api/library/filters/unseen', route => watch.resolve(route), {times:1});
  await page.goto(origin + '/library');
  for (const value of ['soonest', 'latest']) {
    await page.selectOption('#library-sort', value);
    await page.waitForSelector('#library-sort-status.loading-compact');
  }
  await page.click('#filter');
  await page.check('#unseen');
  if (width <= 760) {
    assert.equal(await page.textContent('#show-results'), 'Checking…');
    assert.ok(await page.locator('#filter-feedback').isHidden());
    await page.click('#dismiss');
    await page.waitForSelector('#shade', {state:'hidden'});
  }
  const view = await rect(page, '.media-view');
  const bars = await page.locator('.library-feedback.loading-compact').evaluateAll(nodes =>
    nodes.map(node => {
      const {x, width} = node.getBoundingClientRect();
      const {fontSize, marginBottom, color} = getComputedStyle(node);
      const {height, left, right, backgroundColor, animationName} = getComputedStyle(node, '::after');
      return {x, width, fontSize, marginBottom, color, height, left, right, backgroundColor, animationName};
    }));
  assert.equal(bars.length, 2);
  assert.deepEqual(bars[0], bars[1]);
  assert.deepEqual([bars[0].left, bars[0].right], ['0px', '0px']);
  const {x, width:barWidth, fontSize, marginBottom, height, animationName} = bars[0];
  assert.deepEqual([x, barWidth, fontSize, marginBottom, height], [view.x, view.width, '14px', '14px', '2px']);
  assert.equal(animationName.includes('loading-slide'), motion !== 'reduce');
  await (await waitForRoute(forecast)).fulfill({status:503, body:''});
  await page.waitForSelector('#library-sort-retry');
  assert.ok(await page.locator('#filter-feedback.loading-compact').isVisible());
  await (await waitForRoute(watch)).fulfill({status:503, body:''});
  await page.waitForSelector('#filter-retry');
  await page.click('#library-sort-retry');
  await page.waitForSelector('#library-sort-retry', {state:'hidden'});
  assert.ok(await page.locator('#filter-retry').isVisible());
}

async function checkEnrollment(page) {
  await page.goto(origin + '/settings/users');
  await page.click('.admin-add-button');
  const draft = page.locator('#local-draft');
  const library = draft.locator('[name="library_key"]').first();
  const email = draft.locator('.library-visibility + fieldset [name="add_recipient"]');
  assert.ok(await email.isDisabled());
  await library.check();
  await email.check();
  await library.uncheck();
  assert.ok(await email.isDisabled());
  assert.ok(!await email.isChecked());
}

async function check(browser, width, height, theme, motion) {
  const page = await browser.newPage({viewport:{width, height}, colorScheme:theme, reducedMotion:motion});
  const errors = [];
  page.on('pageerror', error => errors.push(error));
  page.setDefaultTimeout(6000);
  const poster = Promise.withResolvers();
  let pending = Promise.withResolvers();
  // Pause each response independently. No sleeps or assumptions about service speed.
  const respond = async (body, status = 200) => {
    const route = await waitForRoute(pending);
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
    // WebKit can round the scroll position while Playwright centers a tall poster.
    // Measure at pointerdown, before Keep opens the dialog.
    await button.evaluate(node => node.addEventListener('pointerdown', () => {
      window.scrollBeforeDetails = window.scrollY;
    }, {once:true}));
    await Promise.all([request(/view=core/), button.click()]);
    await page.waitForSelector('.loading-details');
    await afterEntrance();
    const initial = await frame(page);
    assert.equal(initial.background, await page.evaluate(() => window.scrollBeforeDetails));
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
  const checkSeriesForecast = async () => {
    const summary = '.details-season-disclosure summary';
    const show = async () => {
      const initial = await open('Series', '.title-details-trigger');
      await Promise.all([request(/\/live$/), respond(pages.library_series)]);
      return initial;
    };
    const fast = await show();
    await respond(pages.forecast);
    await page.waitForSelector(summary);
    await page.waitForSelector('[data-leaving-forecast]');
    const order = await page.locator('.details-scroll').evaluate(el =>
      [...el.querySelectorAll('.details-history, .details-played, [data-leaving-forecast], details')].map(n => n.className));
    assert.deepEqual(order, ['details-history','details-played','details-timeline','details-season-disclosure']);
    await close(fast);

    // Hold the response until the list is actually usable, then expand it.
    // Neither a late forecast nor a retry should move the user's target.
    for (const retry of [false, true]) {
      const slow = await show();
      assert.equal(await page.locator('.details-actions button:enabled').count(), 2);
      await page.locator(summary).click();
      await page.waitForSelector('.details-season-disclosure[open]');
      const position = await rect(page, summary);
      if (retry) {
        await respond('unavailable', 503);
        await page.waitForSelector('.details-status-retry');
        assert.deepEqual(await rect(page, summary), position);
        await Promise.all([request(/\/live$/), page.locator('.details-status-retry').evaluate(el => el.click())]);
      }
      await respond(pages.forecast);
      await page.waitForSelector('.details-season-disclosure[open] + .details-live-status [data-leaving-forecast]');
      assert.deepEqual(await rect(page, summary), position);
      await close(slow);
    }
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
      assert.equal(await page.locator('.details-actions button:disabled').count(),1);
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
      const history = await rect(page,'.details-history p:last-child');
      const watch = await rect(page,'.details-played');
      const gap = watch.y - history.y - history.height;
      assert.ok(gap > 0 && gap <= 16, 'Request history gap: ' + gap);
      assert.ok(watch.y < (await rect(page,'.details-timeline')).y);
      await close(short);

      if (path === '/library') await checkSeriesForecast();
      const long = await open('Series','.title-details-name');
      assert.deepEqual(long.bounds,short.bounds);
      await Promise.all([request(/\/live$/), respond(pages.tv)]);
      const footer = await rect(page,'.details-actions');
      await respond(pages['/live']);
      await page.waitForSelector('.details-timeline');
      await page.locator('.details-season-disclosure summary').click();
      await page.locator('.details-seasons li').last().scrollIntoViewIfNeeded();
      assert.ok(await page.locator('.details-scroll').evaluate(el => el.scrollTop > 0));
      assert.equal(await page.locator('.details-poster').count(),0);
      assert.deepEqual(await frame(page),long);
      assert.deepEqual(await rect(page,'.details-actions'),footer);
      if (path === '/library') {
        assert.deepEqual(await page.locator('.details-actions button').allTextContents(),['Seasons','Delete series']);
        await page.locator('.details-actions [aria-controls="delete-media-dialog"]').click();
        await page.waitForSelector('#delete-media-dialog[open]');
        assert.match(await page.locator('#delete-media-title').textContent(), /Shows 01/);
        await page.locator('#delete-media-dialog .delete-cancel').click();
        await page.waitForSelector('#delete-media-dialog[open]', {state:'detached'});
        continue;
      }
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

    await open('Series','.title-details-trigger');
    await Promise.all([request(/\/live$/), respond(pages.tv)]);
    await respond(pages['/live']);
    await page.locator('.details-actions [aria-controls="season-dialog"]').click();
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
      const count = await rect(page, '#search-status');
      if (width >= 1440) {
        assert.equal(count.y + count.height / 2, expanded.y + expanded.height / 2);
        assert.equal(count.x, expanded.x + expanded.width + 12);
        assert.ok(count.x + count.width < left.x);
      } else {
        assert.ok(count.y + count.height <= expanded.y || count.y >= left.y + left.height);
      }
    };
    assert.ok(shortcuts.x + shortcuts.width <= search.x || shortcuts.y + shortcuts.height <= search.y);
    if (width > 760) {
      assert.equal(search.y + search.height / 2, all.y + all.height / 2);
      assert.ok(search.x + search.width <= all.x && all.x + all.width <= mine.x);
      const toolbar = await rect(page, '.browse-controls[data-kept] .media-search');
      const toggle = await rect(page, '.keep-scope-filter');
      assert.equal(toggle.x + toggle.width, toolbar.x + toolbar.width);
      const view = await rect(page, '.media-view');
      assert.equal(toggle.x + toggle.width, view.x + view.width);
    } else {
      assert.ok(search.y + search.height <= all.y);
    }
    assert.ok(await page.locator('.section-nav').isVisible());
    await page.locator('[data-keep-scope="mine"]').click();
    assert.ok(await page.locator('#browse-empty').isVisible());
    await checkHidden();
    await page.locator('[data-keep-scope="all"]').click();
    assert.deepEqual(await filters(), initial);
    await page.locator('[data-keep-scope="mine"]').click();
    await page.locator('.header-views a[href="/library"]').click();
    await page.waitForURL(origin + '/library');
    await page.locator('.header-views a[href="/kept"]').click();
    await page.waitForURL(origin + '/kept');
    assert.equal(await page.locator('[data-keep-scope="all"]').getAttribute('aria-pressed'), 'true');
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
    await checkLibraryFeedback(page, width, motion);
    await checkEnrollment(page);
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
