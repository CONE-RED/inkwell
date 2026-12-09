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

  // iPhone "Add to Home Screen": app name + run full-screen like the Android install does.
  [['apple-mobile-web-app-capable', 'yes'], ['mobile-web-app-capable', 'yes'],
   ['apple-mobile-web-app-title', 'Inkwell'], ['apple-mobile-web-app-status-bar-style', 'default']]
    .forEach(function (m) {
      if (document.querySelector('meta[name="' + m[0] + '"]')) return;
      var el = document.createElement('meta');
      el.name = m[0];
      el.content = m[1];
      document.head.appendChild(el);
    });

  // Every user chats through their OWN Claude account (bridge /claude-auth/). Until they connect it,
  // show a slim banner with the link. 401 (not signed in to Inkwell) / 403 (pending) -> nothing.
  function claudeBanner() {
    if (location.pathname.indexOf('/auth') === 0) return;
    fetch('/claude-auth/status?quick=1', { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (s) {
        var old = document.getElementById('iw-claude');
        if (s && s.loggedIn && old) old.remove();
        if (!s || s.loggedIn || old) return;
        var a = document.createElement('a');
        a.id = 'iw-claude';
        a.href = '/claude-auth/';
        a.textContent = 'Подключите свой аккаунт Claude, чтобы чат отвечал →';
        a.style.cssText = 'position:fixed;top:calc(env(safe-area-inset-top, 0px) + 10px);left:50%;max-width:calc(100vw - 24px);text-align:center;transform:translateX(-50%);z-index:9999;' +
          'padding:8px 16px;border-radius:999px;background:#c96442;color:#fff;font:500 14px/1.4 system-ui,sans-serif;' +
          'text-decoration:none;box-shadow:0 4px 16px rgba(0,0,0,.18)';
        document.body.appendChild(a);
      })
      .catch(function () {});
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', claudeBanner);
  else claudeBanner();
  setInterval(claudeBanner, 60000); // SPA: also catches "just signed in to Inkwell" without a reload
})();
