(() => {
  const list = document.getElementById('growth-loops-list');
  if (!list) return;
  const escape = (value) => String(value ?? '').replace(/[&<>'"]/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
  const csrf = () => decodeURIComponent((document.cookie.match(/(?:^|;\s*)dashboard_csrf=([^;]+)/) || [])[1] || '');
  const decisions = document.getElementById('growth-decisions');

  function render(payload) {
    const loops = payload.loops || [];
    list.innerHTML = loops.map((loop) => {
      const pauseLabel = loop.status === 'paused' ? 'Resume' : 'Pause';
      const next = loop.status === 'paused' ? 'active' : 'paused';
      const lastRun = loop.last_run ? `${escape(loop.last_run.status)}${loop.last_run.summary && loop.last_run.summary.reason ? ' · ' + escape(loop.last_run.summary.reason) : ''}` : 'not run yet';
      return `<article class="growth-loop-row">
        <div><strong>${escape(loop.title)}</strong><small>${escape(loop.domain)} · ${loop.signals} signal${loop.signals === 1 ? '' : 's'} · last run: ${lastRun}</small></div>
        <div class="growth-loop-meta">
          <span class="growth-pill ${escape(loop.status)}">${escape(loop.status)}</span>
          <span class="growth-pill ${escape(loop.health)}">${escape(loop.health)}</span>
          <button class="ghost-button" type="button" data-growth-toggle="${escape(loop.name)}" data-next="${next}">${pauseLabel}</button>
        </div>
      </article>`;
    }).join('') || '<p>No growth loops registered.</p>';
    const recent = payload.recent_decisions || [];
    decisions.innerHTML = `<h3>Recent learning decisions</h3>` + (recent.length
      ? recent.slice(0, 8).map((d) => `<div class="growth-decision-row"><span>${escape(d.loop)} · ${escape(d.action)} · ${escape(d.subject)}</span><span>${escape(String(d.created_at || '').slice(0, 16))}</span></div>`).join('')
      : '<div class="growth-decision-row"><span>No decisions yet — loops are collecting evidence.</span></div>');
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

  document.getElementById('growth-cycle-run')?.addEventListener('click', async (event) => {
    const button = event.currentTarget;
    button.disabled = true; button.textContent = 'Running…';
    try {
      await fetch('/api/growth/cycle', { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': csrf() } });
      await load();
    } finally { button.disabled = false; button.textContent = 'Run learning cycle'; }
  });

  load();
})();
