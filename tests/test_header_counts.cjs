const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync('templates/shared_header_counts.js', 'utf8');

async function header({initial = '', scope = 'session', cache, response, blocked = false, pathname = '/'} = {}) {
    const leaving = {textContent: initial}, kept = {textContent: initial};
    let calls = 0, changed, restore;
    vm.runInNewContext(script, {
        location: {pathname},
        document: {
            querySelector: () => ({dataset: {countScope: scope}}),
            getElementById: id => id === 'leaving-total' ? leaving : kept,
        },
        sessionStorage: {
            getItem() { if (blocked) throw Error(); return cache; },
            setItem(key, value) { if (blocked) throw Error(); cache = value; },
        },
        MutationObserver: class {
            constructor(callback) { changed = callback; }
            observe() {}
        },
        window: {addEventListener(name, fn) { if (name === 'pageshow') restore = fn; }},
        fetch: async () => { calls++; return response; },
        AbortController, setTimeout, clearTimeout,
    });
    await new Promise(resolve => setImmediate(resolve));
    return {leaving, kept, calls, changed, restore, cache: () => cache};
}

test('live badges never reuse or store counts from another access check', async () => {
    const cache = JSON.stringify({scope:'live', at:Date.now(), leaving:9, kept:5});
    const page = await header({scope:'live', cache, pathname:'/settings/users',
        response:{ok:true, json:async () => ({leaving:1, kept:0})}});
    assert.equal(page.calls, 1);
    assert.equal(page.leaving.textContent, '1');
    assert.equal(page.kept.textContent, '0');
    assert.equal(page.cache(), cache);
});

test('library uses its own totals and refreshes on a history restore without storage', async () => {
    const page = await header({initial:'0', pathname:'/library', blocked:true,
        response:{ok:true, json:async () => ({leaving:7, kept:2})}});
    assert.equal(page.calls, 0);
    page.restore({persisted:true});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(page.leaving.textContent, '7');
    assert.equal(page.kept.textContent, '2');
});

test('browse pages seed and update totals for subsequent navigation without another request', async () => {
    const browse = await header({initial: '0'});
    assert.equal(browse.calls, 0);
    browse.kept.textContent = '21';
    browse.changed();
    const admin = await header({cache: browse.cache()});
    assert.equal(admin.calls, 0);
    assert.equal(admin.leaving.textContent, '0');
    assert.equal(admin.kept.textContent, '21');
});

test('expired or unrelated totals are never shown during an outage', async () => {
    for (const [scope, at] of [['other', Date.now()], ['session', Date.now() - 31000]]) {
        const cache = JSON.stringify({scope, at, leaving: 1, kept: 2});
        const admin = await header({cache, response: {ok: false}});
        assert.equal(admin.calls, 1);
        assert.equal(admin.kept.textContent, '');
    }
});

test('blocked storage still allows background counts and rejects invalid responses', async () => {
    for (const kept of [0, -1, null, '3']) {
        const admin = await header({blocked: true, response: {ok: true, json: async () => ({leaving: 42, kept})}});
        assert.equal(admin.leaving.textContent, kept === 0 ? '42' : '');
    }
});
