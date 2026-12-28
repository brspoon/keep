const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const script = fs.readFileSync('templates/shared_header_counts.js', 'utf8');

async function header({initial = '', scope = 'session', cache, response, blocked = false} = {}) {
    const leaving = {textContent: initial}, kept = {textContent: initial};
    let calls = 0, changed;
    vm.runInNewContext(script, {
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
        window: {addEventListener() {}},
        fetch: async () => { calls++; return response; },
        AbortController, setTimeout, clearTimeout,
    });
    await new Promise(resolve => setImmediate(resolve));
    return {leaving, kept, calls, changed, cache: () => cache};
}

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
