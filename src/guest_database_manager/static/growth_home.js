(() => {
  const main = document.querySelector('.main-grid');
  const host = main?.parentElement;
  if (!main || !host) return;
  const escape = (value) => String(value ?? '').replace(/[&<>'"]/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
  const csrf = () => decodeURIComponent((document.cookie.match(/(?:^|;\s*)dashboard_csrf=([^;]+)/) || [])[1] || '');

  const section = document.createElement('section');
  section.className = 'panel growth-home-panel';
  section.setAttribute('aria-labelledby', 'growth-home-title');
  section.innerHTML = `<div class="section-heading"><div><p class="eyebrow">Self-learning</p><h2 id="growth-home-title">Growth loops and alerts</h2><p class="tool-copy">Every loop measures its own outcomes and only changes behaviour with evidence. Pause any loop at any time; nothing spends money or replies automatically.</p></div><a class="secondary-button" href="/insights#growth-loops-title">Open in Podcast Reach</a></div><div id="growth-home-alerts" class="growth-home-alerts" aria-live="polite"></div><div id="growth-home-list" class="growth-loop-list">Loading growth loops…</div>`;
  // Keep this secondary panel out of .main-grid so it never consumes a column
  // meant for the guest list (main column) or guest tools (sidebar).
  main.insertAdjacentElement('afterend', section);

  const list = section.querySelector('#growth-home-list');
  const alertsBox = section.querySelector('#growth-home-alerts');

  function render(payload) {
    const alerts = payload.alerts || [];
    alertsBox.innerHTML = alerts.length
      ? `<h3>Alerts</h3>` + alerts.map((a) => `<div class="growth-alert ${escape(a.level)}"><strong>${escape(a.type.replace(/_/g, ' '))}</strong><span>${escape(a.message)}</span></div>`).join('')
      : '';
    const loops = payload.loops || [];
    list.innerHTML = loops.map((loop) => `<article class="growth-loop-row"><div><strong>${escape(loop.title)}</strong><small>${escape(loop.domain)} · ${loop.signals} signal${loop.signals === 1 ? '' : 's'} · ${loop.last_run ? escape(loop.last_run.status) : 'not run yet'}</small></div><div class="growth-loop-meta"><span class="growth-pill ${escape(loop.status)}">${escape(loop.status)}</span><span class="growth-pill ${escape(loop.health)}">${escape(loop.health)}</span><button class="ghost-button" type="button" data-growth-toggle="${escape(loop.name)}" data-next="${loop.status === 'paused' ? 'active' : 'paused'}">${loop.status === 'paused' ? 'Resume' : 'Pause'}</button></div></article>`).join('');
  }

  async function load() {
    try {
      const response = await fetch('/api/growth/overview', { credentials: 'same-origin', headers: { Accept: 'application/json' } });
      if (!response.ok) throw new Error('overview failed');
      render(await response.json());
    } catch (error) {
      list.textContent = 'Growth loops are unavailable right now.';
    }
  }

  list.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-growth-toggle]');
    if (!button) return;
    button.disabled = true;
    try {
      await fetch(`/api/growth/loops/${encodeURIComponent(button.dataset.growthToggle)}/status`, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
        body: JSON.stringify({ status: button.dataset.next }),
      });
      await load();
    } catch (error) { button.disabled = false; }
  });

  load();
})();
