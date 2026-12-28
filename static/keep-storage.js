/* Sum exact file bytes before rounding. Missing sizes never count as zero. */
window.KeepStorage = (() => {
  const available = bytes => Number.isSafeInteger(bytes) && bytes >= 0;
  function format(bytes) {
    if (!available(bytes)) return 'Size unavailable';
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
    const amount = total.querySelector('.storage-size');
    const pending = bytes === undefined;
    const compactError = !pending && !available(bytes) && total.classList.contains('browse-storage');
    amount.textContent = pending ? '' : compactError ? 'Size N/A' : format(bytes);
    amount.title = compactError ? 'Size unavailable' : '';
  }

  return {format, heading};
})();
