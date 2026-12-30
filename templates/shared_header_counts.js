// Restore this session's badges as the header is parsed, before deferred scripts.
(() => {
    const scope = document.querySelector('.header-views')?.dataset.countScope;
    const leaving = document.getElementById('leaving-total');
    const kept = document.getElementById('kept-total');
    if (!scope || !leaving || !kept) return;

    const key = 'keep.headerCounts';
    const liveOnly = scope === 'live';
    const valid = counts => [counts?.leaving, counts?.kept].every(n => Number.isSafeInteger(n) && n >= 0);
    function remember(counts) {
        if (liveOnly) return;
        try {
            sessionStorage.setItem(key, JSON.stringify({scope, at: Date.now(), leaving: counts.leaving, kept: counts.kept}));
        } catch { /* Storage may be disabled. */ }
    }

    const rendered = leaving.textContent && kept.textContent;
    if (rendered) {
        function capture() {
            const counts = {leaving: Number(leaving.textContent), kept: Number(kept.textContent)};
            if (valid(counts)) remember(counts);
        }
        capture();
        const observer = new MutationObserver(capture);
        for (const badge of [leaving, kept]) observer.observe(badge, {childList: true});
        // Leaving and Kept have their own refresh logic. Library still
        // needs the normal freshness check when restored from history.
        if (location.pathname !== '/library') return;
    }

    function show(counts) {
        leaving.textContent = String(counts.leaving);
        kept.textContent = String(counts.kept);
    }

    let request;
    async function load() {
        try {
            const cached = liveOnly ? null : JSON.parse(sessionStorage.getItem(key));
            if (cached?.scope === scope && valid(cached) && Date.now() - cached.at < 30000) {
                show(cached);
                return;
            }
        } catch { /* Fetch directly if the cache is unavailable. */ }

        const controller = new AbortController();
        request = controller;
        const timeout = setTimeout(() => controller.abort(), 20000);
        try {
            const response = await fetch('/api/counts', {cache: 'no-store', signal: controller.signal});
            if (!response.ok || response.redirected) return;
            const counts = await response.json();
            if (controller.signal.aborted || !valid(counts)) return;
            show(counts);
            remember(counts);
        } catch { /* Leave unknown counts blank if the request fails. */ }
        finally { clearTimeout(timeout); }
    }

    window.addEventListener('pagehide', () => request?.abort());
    window.addEventListener('pageshow', event => { if (event.persisted) load(); });
    if (!rendered) load();
})();
