/* Request visible posters first, then one viewport ahead. Native lazy loading
   remains the fallback; no inventory-wide preload or background downloads. */
(() => {
  if (!('IntersectionObserver' in window)) return;
  // The wrapper keeps its dimensions even when offscreen rendering is skipped.
  const posters = document.querySelectorAll('.library-management-ui .poster-wrap');
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      const image = entry.target.querySelector('img.poster');
      const rect = entry.boundingClientRect;
      image.fetchPriority = rect.top < window.innerHeight && rect.bottom > 0 ? 'high' : 'low';
      image.loading = 'eager';
      observer.unobserve(entry.target);
    }
  }, {rootMargin: `${window.innerHeight}px 0px`});
  for (const image of posters) observer.observe(image);
})();
