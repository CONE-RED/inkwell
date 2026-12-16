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
        if (s) markClaude(s.loggedIn);
        var old = document.getElementById('iw-claude');
        if (s && s.loggedIn && old) old.remove();
        if (!s || s.loggedIn || old) return;
        var a = document.createElement('a');
        a.id = 'iw-claude';
        a.href = '/claude-auth/';
        a.textContent = 'Подключите свой аккаунт Claude, чтобы чат отвечал →';
        a.style.cssText = 'position:fixed;top:calc(env(safe-area-inset-top, 0px) + 10px);left:50%;width:max-content;max-width:calc(100vw - 24px);text-align:center;transform:translateX(-50%);z-index:9999;' +
          'padding:8px 16px;border-radius:999px;background:#c96442;color:#fff;font:500 14px/1.4 system-ui,sans-serif;' +
          'text-decoration:none;box-shadow:0 4px 16px rgba(0,0,0,.18)';
        document.body.appendChild(a);
      })
      .catch(function () {});
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', claudeBanner);
  else claudeBanner();
  setInterval(claudeBanner, 60000); // SPA: also catches "just signed in to Inkwell" without a reload

  // ---- Settings: a "Claude" section + simple mode (what is hidden: custom.css)
  var claudeOn = null;
  function markClaude(on) {
    claudeOn = on;
    var dot = document.querySelector('#iw-nav-claude .iw-dot');
    if (dot) dot.setAttribute('data-on', on ? '1' : '0');
  }

  function showAll(on) {
    if (on) root.setAttribute('data-iw-all', '');
    else root.removeAttribute('data-iw-all');
    try { localStorage.setItem('iw-all-settings', on ? '1' : '0'); } catch (e) {}
    var b = document.getElementById('iw-nav-all');
    if (b) b.textContent = on ? 'Скрыть лишние настройки' : 'Показать все настройки';
    // never stay on a section that is no longer in the menu
    var cur = document.querySelector('#settings-tabs-container [role="tab"][aria-selected="true"]');
    var first = document.querySelector('#settings-tabs-container [aria-controls="tab-general"]');
    if (!on && cur && first && getComputedStyle(cur).display === 'none') first.click();
  }
  var all = false;
  try { all = localStorage.getItem('iw-all-settings') === '1'; } catch (e) {}
  if (all) root.setAttribute('data-iw-all', '');

  function navButton(id, html, onclick) {
    var b = document.createElement('button');
    b.type = 'button';
    b.id = id;
    b.className = 'iw-nav';
    b.innerHTML = html;
    b.addEventListener('click', onclick);
    return b;
  }

  function closeClaude(modal) {
    modal.removeAttribute('data-iw');
    var f = document.getElementById('iw-claude-panel');
    if (f) f.remove();
  }

  function openClaude(modal) {
    closeClaude(modal);
    var f = document.createElement('iframe');
    f.id = 'iw-claude-panel';
    f.title = 'Claude';
    f.src = '/claude-auth/?embed=1&theme=' + (root.classList.contains('dark') ? 'dark' : 'light');
    modal.appendChild(f);
    modal.setAttribute('data-iw', 'claude');
  }

  function extendSettings() {
    var nav = document.getElementById('settings-tabs-container');
    var tabs = nav && nav.querySelector('.tabs');
    if (!tabs || document.getElementById('iw-nav-claude')) return;
    var modal = nav.parentElement;
    tabs.prepend(navButton('iw-nav-claude',
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">' +
      '<path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6L5.6 18.4"/></svg><span>Claude</span><span class="iw-dot"></span>',
      function () { openClaude(modal); }));
    tabs.append(navButton('iw-nav-all', '', function () { showAll(!root.hasAttribute('data-iw-all')); }));
    showAll(root.hasAttribute('data-iw-all'));
    if (claudeOn !== null) markClaude(claudeOn);
    // any regular tab takes over again
    nav.addEventListener('click', function (e) {
      if (e.target.closest('[role="tab"]')) closeClaude(modal);
    });
  }
  new MutationObserver(extendSettings).observe(root, { childList: true, subtree: true });

  // the embedded page reports connect / disconnect
  window.addEventListener('message', function (e) {
    if (e.origin === location.origin && e.data === 'iw-claude-changed') claudeBanner();
  });
})();
