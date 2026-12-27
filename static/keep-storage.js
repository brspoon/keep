/* Sum exact file bytes before rounding. Missing sizes never count as zero. */
window.KeepStorage = (() => {
  function format(bytes) {
    if (!Number.isSafeInteger(bytes) || bytes < 0) return 'Size unavailable';
    let value = bytes;
    for (const unit of ['B', 'KB', 'MB', 'GB', 'TB']) {
      if (value < 1024 || unit === 'TB') {
        return value.toFixed(unit === 'TB' ? 2 : unit === 'B' || unit === 'KB' ? 0 : 1) + ' ' + unit;
      }
      value /= 1024;
    }
  }

  function heading(section, count, bytes) {
    const total = section.querySelector('.storage');
    if (!total) return;
    total.querySelector('.unit').textContent = count === 1 ? 'title' : 'titles';
    total.querySelector('strong').textContent = format(bytes);
  }

  return {format, heading};
})();
