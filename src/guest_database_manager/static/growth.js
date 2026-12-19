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

  // ---- Controlled growth experiments ------------------------------------
  const experimentsList = document.getElementById('growth-experiments-list');
  const experimentForm = document.getElementById('growth-experiment-form');
  const experimentToggle = document.getElementById('growth-experiment-toggle');
  const experimentMessage = document.getElementById('growth-experiment-message');
  const experimentTemplate = document.getElementById('growth-experiment-template');
  const metricLabels = {
    organic_reach: 'Organic reach', conversion_rate_pct: 'Conversion rate %', site_to_podcast_conversion_pct: 'Site → podcast conversion %',
    email_subscribers_gained: 'Email subscribers gained', guest_shares: 'Guest shares', youtube_ctr_pct: 'YouTube CTR %',
    youtube_retention_30s_pct: 'YouTube 30s retention %', average_view_duration_seconds: 'Avg view duration (s)',
    video_views: 'Video views', plays: 'Plays', downloads: 'Downloads', followers_gained: 'Followers gained', subscribers: 'Subscribers',
  };
  const templates = {
    posting_time: {
      name: 'Posting time test — current schedule vs evening window',
      hypothesis: 'Publishing clips in an evening window increases measured reach compared with the current morning schedule.',
      primary_metric: 'organic_reach', control_label: 'Current morning schedule', treatment_label: 'Evening posting window (18:00–21:00)',
    },
    clip_hook: {
      name: 'Clip hook test — topic intro vs strongest moment',
      hypothesis: 'Opening clips with the strongest conversation moment lifts first-30-second retention compared with a topic intro.',
      primary_metric: 'youtube_retention_30s_pct', control_label: 'Topic intro hook', treatment_label: 'Strongest-moment hook',
    },
    cta_wording: {
      name: 'CTA wording test — listen only vs subscribe + episode alerts',
      hypothesis: 'A subscribe + episode-alert CTA increases owned-audience conversions compared with a listen-only CTA.',
      primary_metric: 'email_subscribers_gained', control_label: 'Listen-only CTA', treatment_label: 'Subscribe + episode alerts CTA',
    },
    cadence: {
      name: 'Per-platform cadence test — prioritised high-return platforms',
      hypothesis: 'Prioritising higher-return platforms with a lighter cadence improves reach per post and avoids monthly publishing limits.',
      primary_metric: 'organic_reach', control_label: 'Current all-platform cadence', treatment_label: 'Prioritised Facebook, Threads, Bluesky, YouTube cadence',
    },
  };
  const localDate = (offsetDays = 0) => {
    const d = new Date();
    d.setDate(d.getDate() + offsetDays);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  };
  const setExperimentFormOpen = (open) => {
    if (!experimentForm) return;
    experimentForm.hidden = !open;
    experimentToggle?.setAttribute('aria-expanded', String(open));
    if (open) {
      if (experimentForm.elements.starts_on && !experimentForm.elements.starts_on.value) experimentForm.elements.starts_on.value = localDate();
      if (experimentForm.elements.ends_on && !experimentForm.elements.ends_on.value) experimentForm.elements.ends_on.value = localDate(14);
      experimentForm.elements.name?.focus();
    }
  };
  const experimentStatusClass = (status) => status === 'running' ? 'ok' : status === 'completed' ? 'active' : status === 'paused' ? 'paused' : 'stale';
  function renderExperiments(experiments) {
    if (!experimentsList) return;
    if (!experiments.length) {
      experimentsList.innerHTML = '<p class="growth-experiment-empty">No experiments yet. Start with posting time, clip hook, CTA wording, or per-platform cadence — one variable at a time for two weeks.</p>';
      return;
    }
    experimentsList.innerHTML = experiments.map((item) => {
      const actions = [];
      if (item.status === 'draft' || item.status === 'paused') actions.push(`<button type="button" class="secondary-button" data-experiment-status="running" data-experiment-id="${Number(item.id)}">${item.status === 'paused' ? 'Resume' : 'Start experiment'}</button>`);
      if (item.status === 'running') actions.push(`<button type="button" class="ghost-button" data-experiment-status="paused" data-experiment-id="${Number(item.id)}">Pause</button>`, `<button type="button" class="secondary-button" data-experiment-status="completed" data-experiment-id="${Number(item.id)}">Mark complete</button>`);
      return `<article class="growth-experiment-row">
        <div class="growth-experiment-copy">
          <div class="growth-experiment-heading"><strong>${escape(item.name)}</strong><span class="growth-pill ${experimentStatusClass(item.status)}">${escape(item.status)}</span></div>
          <p>${escape(item.hypothesis)}</p>
          <small>Metric: ${escape(metricLabels[item.primary_metric] || item.primary_metric)} · Control: ${escape(item.control_label)} · Treatment: ${escape(item.treatment_label)}${item.starts_on ? ` · ${escape(item.starts_on)} → ${escape(item.ends_on || 'open')}` : ''}</small>
        </div>
        <div class="growth-experiment-actions">${actions.join('')}</div>
      </article>`;
    }).join('');
  }
  async function loadExperiments() {
    if (!experimentsList) return;
    try {
      const response = await fetch('/api/growth-intelligence', { credentials: 'same-origin', headers: { Accept: 'application/json' } });
      if (!response.ok) throw new Error('experiments failed');
      const payload = await response.json();
      renderExperiments(payload.experiments || []);
    } catch (error) {
      experimentsList.textContent = 'Experiments are unavailable right now.';
    }
  }
  experimentTemplate?.addEventListener('change', () => {
    const preset = templates[experimentTemplate.value];
    if (!preset || !experimentForm) return;
    Object.entries(preset).forEach(([key, value]) => {
      if (experimentForm.elements[key]) experimentForm.elements[key].value = value;
    });
  });
  experimentToggle?.addEventListener('click', () => {
    setExperimentFormOpen(experimentForm?.hidden);
  });
  experimentForm?.querySelector('[data-experiment-cancel]')?.addEventListener('click', () => {
    setExperimentFormOpen(false);
  });
  experimentForm?.addEventListener('submit', async (event) => {
    event.preventDefault();
    const submit = experimentForm.querySelector('button[type="submit"]');
    const payload = Object.fromEntries(new FormData(experimentForm).entries());
    delete payload.template;
    submit.disabled = true;
    experimentMessage.textContent = 'Saving draft experiment…';
    experimentMessage.className = 'message full-width pending';
    try {
      const response = await fetch('/api/growth-intelligence/experiments', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
        body: JSON.stringify(payload),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || 'Could not create experiment.');
      experimentForm.reset();
      experimentMessage.textContent = 'Draft experiment saved. Start it when you are ready to begin the two-week test.';
      experimentMessage.className = 'message full-width success';
      setExperimentFormOpen(false);
      await loadExperiments();
    } catch (error) {
      experimentMessage.textContent = error.message;
      experimentMessage.className = 'message full-width error';
    } finally {
      submit.disabled = false;
    }
  });
  experimentsList?.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-experiment-status]');
    if (!button) return;
    button.disabled = true;
    try {
      const response = await fetch('/api/growth-intelligence/experiments', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
        body: JSON.stringify({ id: Number(button.dataset.experimentId), status: button.dataset.experimentStatus }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || 'Could not update experiment.');
      await loadExperiments();
    } catch (error) {
      experimentsList.insertAdjacentHTML('afterbegin', `<p class="message error">${escape(error.message)}</p>`);
      button.disabled = false;
    }
  });

  load();
  loadExperiments();
})();
