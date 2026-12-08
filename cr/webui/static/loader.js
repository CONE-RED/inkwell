// Inkwell UI defaults (loaded by Open WebUI's index.html via /static/loader.js).
(function () {
  // Default text scale. Open WebUI's own default is 1, which looks small next to claude.ai / ChatGPT.
  // Users can still pick any other value in Settings > Interface; only "1" is treated as "not set".
  var DEFAULT_SCALE = '1.15';
  var root = document.documentElement;

  function applyScale() {
    var v = root.style.getPropertyValue('--app-text-scale').trim();
    if (v === '' || v === '1') root.style.setProperty('--app-text-scale', DEFAULT_SCALE);
  }
  applyScale();
  new MutationObserver(applyScale).observe(root, { attributes: true, attributeFilter: ['style'] });

  // Sidebar open by default on desktop (Open WebUI starts it collapsed until the user opens it once).
  try {
    if (localStorage.getItem('sidebar') === null) localStorage.setItem('sidebar', 'true');
  } catch (e) {}
})();
