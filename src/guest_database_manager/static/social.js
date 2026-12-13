(() => {
  const $ = (selector) => document.querySelector(selector);
  const csrf = () => decodeURIComponent((document.cookie.match(/(?:^|;\s*)dashboard_csrf=([^;]+)/) || [])[1] || "");
  const escape = (value) => String(value ?? '').replace(/[&<>'"]/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[char]));
  const number = (value) => Number(value || 0).toLocaleString();
  const labels = {
    instagram: 'Instagram', tiktok: 'TikTok', youtube: 'YouTube Shorts', facebook: 'Facebook',
    threads: 'Threads', linkedin: 'LinkedIn', bluesky: 'Bluesky', x: 'X',
  };
  let library = { clips: [], queue: [], guests: {}, stats: {} };
  let captions = {};
  let captionOverrides = {};

  async function request(url, options = {}) {
    const response = await fetch(url, {
      credentials: 'same-origin',
      ...options,
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrf(),
        ...(options.headers || {}),
      },
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || `Request failed (${response.status})`);
    return payload;
  }

  function message(text, tone = '') {
    const target = $('#social-message');
    if (!target) return;
    target.textContent = text;
    target.className = `message ${tone}`.trim();
  }

  function renderStats() {
    const stats = library.stats || {};
    $('#stat-clips').textContent = number(stats.clips);
    $('#stat-ready').textContent = number(stats.ready);
    $('#stat-scheduled').textContent = number(stats.scheduled);
    $('#stat-posted').textContent = number(stats.posted);
    $('#stat-failed').textContent = number(stats.failed);
  }

  function renderGuestOptions() {
    const select = $('#clip-guest');
    const current = select.value;
    const guests = Object.keys(library.guests || {}).sort((a, b) => a.localeCompare(b));
    select.innerHTML = '<option value="">All guests</option>' + guests.map((guest) => `<option value="${escape(guest)}">${escape(guest)} (${number(library.guests[guest])})</option>`).join('');
    select.value = current;
    const windowSelect = $('#window-guest');
    const windowCurrent = windowSelect.value;
    windowSelect.innerHTML = '<option value="">Choose a guest</option>' + guests.map((guest) => `<option value="${escape(guest)}">${escape(guest)}</option>`).join('');
    windowSelect.value = windowCurrent;
  }

  function formatDate(value) {
    if (!value) return '—';
    try {
      return new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
    } catch {
      return value;
    }
  }

  function clipCard(clip) {
    const short = Number(clip.duration_seconds) <= 90;
    const ready = clip.status === 'ready' && Boolean(clip.bundle_upload_id);
    const next = clip.next_post_at ? `Next ${formatDate(clip.next_post_at)}` : 'Not scheduled';
    return `<article class="clip-card" data-clip="${clip.id}" data-search="${escape(`${clip.guest_name} ${clip.topic} ${clip.source_filename}`.toLowerCase())}" data-guest="${escape(clip.guest_name || '')}" data-status="${escape(clip.status)}">
      <header><div><p class="eyebrow">${escape(clip.guest_name || clip.initials || 'Unassigned')}</p><h3>${escape(clip.topic)}</h3><p>${escape(clip.source_filename)}</p></div><span class="clip-status ${escape(clip.status)}">${ready ? 'Ready' : clip.status === 'local' ? 'Upload needed' : 'Failed'}</span></header>
      <div class="clip-meta"><span>${Number(clip.duration_seconds || 0).toFixed(1)}s</span><span>${escape(String(clip.width || ''))}×${escape(String(clip.height || ''))}</span><span>${short ? 'Short clip' : 'Long — excluded'}</span><span>${number(clip.scheduled_count)} scheduled</span></div>
      <p class="field-hint">${escape(next)}</p>
      <div class="clip-actions">${ready && short ? `<button class="primary-button" type="button" data-schedule-clip="${clip.id}">Schedule</button>` : `<span class="field-hint">${ready ? 'Long clips are not posted.' : 'Upload to Bundle to enable scheduling.'}</span>`}</div>
    </article>`;
  }

  function applyFilters() {
    const query = $('#clip-search').value.trim().toLowerCase();
    const guest = $('#clip-guest').value;
    const status = $('#clip-status').value;
    document.querySelectorAll('.clip-card').forEach((card) => {
      const show = (!query || card.dataset.search.includes(query))
        && (!guest || card.dataset.guest === guest)
        && (!status || card.dataset.status === status);
      card.hidden = !show;
    });
  }

  function renderClips() {
    const grid = $('#clip-grid');
    const clips = library.clips || [];
    grid.innerHTML = clips.length ? clips.map(clipCard).join('') : '<p>No clips imported yet.</p>';
    applyFilters();
  }

  function renderQueue() {
    const rows = library.queue || [];
    const target = $('#social-queue');
    target.innerHTML = rows.length ? rows.slice(0, 60).map((post) => `<article class="queue-row"><div><strong>${escape(post.topic)}</strong><small>${escape(post.guest_name || '')} · ${escape(labels[post.platform] || post.platform)} · ${formatDate(post.scheduled_for)}</small><div class="queue-meta"><span class="queue-status ${escape(post.status)}">${escape(post.status)}</span>${post.provider_permalink ? `<a class="inline-link" href="${escape(post.provider_permalink)}" target="_blank" rel="noopener">View post</a>` : ''}${post.last_error ? `<span>${escape(post.last_error)}</span>` : ''}</div></div><div>${post.status === 'scheduled' ? `<button class="ghost-button" type="button" data-cancel-post="${post.id}">Cancel</button>` : ''}</div></article>`).join('') : '<p>No scheduled or recent posts yet.</p>';
  }

  const accountFields = {
    bluesky: [
      ['identifier', 'Bluesky handle', 'mirrortalk.bsky.social'],
      ['app_password', 'App password', 'xxxx-xxxx-xxxx-xxxx'],
    ],
    wordpress: [
      ['base_url', 'Site URL', 'https://mirrortalkpodcast.com'],
      ['username', 'WordPress username', ''],
      ['app_password', 'Application password', ''],
    ],
  };

  function renderAccountFields() {
    const platform = $('#account-platform').value;
    $('#account-fields').innerHTML = (accountFields[platform] || []).map(([name, label, placeholder]) =>
      `<label>${escape(label)}<input name="${name}" placeholder="${escape(placeholder)}" ${name === 'app_password' ? 'type="password"' : ''} required></label>`
    ).join('');
  }

  function renderAccounts(payload) {
    const accounts = payload.accounts || [];
    $('#accounts-summary').textContent = `${accounts.length} connected`;
    $('#social-accounts').innerHTML = accounts.length ? accounts.map((account) => `<article class="account-row"><div><strong>${escape(account.account_label)}</strong><small>${escape(account.platform)} · ${escape(account.username || '')}</small></div><span class="queue-status ${account.status === 'connected' ? 'posted' : 'failed'}">${escape(account.status)}</span><button class="ghost-button" type="button" data-delete-account="${account.id}">Disconnect</button></article>`).join('') : '<p>No first-party accounts connected yet.</p>';
  }

  async function loadAutopilot() {
    try {
      const payload = await request('/api/social/ingest?limit=12');
      const held = payload.held || [];
      const events = payload.events || [];
      $('#autopilot-summary').textContent = held.length
        ? `${held.length} waiting for you`
        : events.length ? 'All clips matched' : 'No clips scanned yet';
      $('#autopilot-held').innerHTML = held.length
        ? held.map((clip) => `<article class="account-row"><div><strong>${escape(clip.source_filename)}</strong><small>${escape(clip.guest_name || 'Guest unknown')} · ${escape(clip.topic || '')}</small></div><span class="queue-status failed">needs review</span></article>`).join('')
        : '';
      $('#autopilot-events').innerHTML = events.length
        ? events.slice(0, 8).map((event) => `<article class="account-row"><div><strong>${escape(event.source_filename)}</strong><small>${escape(event.reason || '')}</small></div><span class="queue-status ${event.status === 'duplicate' || event.status === 'rejected' ? 'failed' : 'posted'}">${escape(event.status)}</span></article>`).join('')
        : '<p>No intake activity yet. Run <code>scripts/social_watch.py</code> on the Mac that holds the clips.</p>';
    } catch (error) {
      $('#autopilot-summary').textContent = 'Intake unavailable';
    }
  }

  async function loadAccounts() {
    renderAccounts(await request('/api/social/accounts'));
  }

  $('#account-platform').addEventListener('change', renderAccountFields);
  $('#account-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const credentials = {};
    form.querySelectorAll('#account-fields input').forEach((input) => { credentials[input.name] = input.value.trim(); });
    const target = $('#account-message');
    target.textContent = 'Verifying credentials…';
    try {
      await request('/api/social/accounts', {
        method: 'POST',
        body: JSON.stringify({
          platform: $('#account-platform').value,
          account_label: form.elements.account_label.value.trim(),
          credentials,
        }),
      });
      target.textContent = 'Account connected.';
      form.reset();
      renderAccountFields();
      await loadAccounts();
      await loadAutopilot();
    } catch (error) {
      target.textContent = error.message;
    }
  });

  $('#social-accounts').addEventListener('click', async (event) => {
    const button = event.target.closest('[data-delete-account]');
    if (!button) return;
    try {
      await request(`/api/social/accounts/${button.dataset.deleteAccount}`, { method: 'DELETE' });
      await loadAccounts();
    } catch (error) {
      message(error.message, 'error');
    }
  });

  async function load() {
    library = await request('/api/social/library');
    renderStats();
    renderGuestOptions();
    renderClips();
    renderQueue();
    await loadAccounts();
    await loadAutopilot();
    await loadAmplification();
  }

  async function openSchedule(clipId) {
    const clip = (library.clips || []).find((item) => String(item.id) === String(clipId));
    if (!clip) return;
    captions = {};
    captionOverrides = {};
    const data = await request(`/api/social/clips/${clipId}/captions`);
    captions = data.drafts || {};
    $('#schedule-clip-id').value = clip.id;
    $('#schedule-clip-label').textContent = `${clip.guest_name || clip.initials} · ${clip.topic} · ${Number(clip.duration_seconds).toFixed(1)}s`;
    const platformSelect = $('#caption-platform');
    platformSelect.innerHTML = Object.keys(labels).map((platform) => `<option value="${platform}">${escape(labels[platform])}</option>`).join('');
    platformSelect.value = 'instagram';
    $('#caption-text').value = captions.instagram || '';
    const when = new Date();
    when.setDate(when.getDate() + 1);
    when.setHours(9, 0, 0, 0);
    const pad = (value) => String(value).padStart(2, '0');
    $('#schedule-time').value = `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())}T${pad(when.getHours())}:${pad(when.getMinutes())}`;
    $('#schedule-panel').hidden = false;
    $('#schedule-panel').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function platformValues(scope) {
    return [...scope.querySelectorAll('input[name="platform"]:checked')].map((input) => input.value);
  }

  $('#clip-grid').addEventListener('click', (event) => {
    const button = event.target.closest('[data-schedule-clip]');
    if (!button) return;
    openSchedule(button.dataset.scheduleClip).catch((error) => message(error.message, 'error'));
  });

  $('#clip-search').addEventListener('input', applyFilters);
  $('#clip-guest').addEventListener('change', applyFilters);
  $('#clip-status').addEventListener('change', applyFilters);
  $('#schedule-close').addEventListener('click', () => { $('#schedule-panel').hidden = true; });

  $('#caption-platform').addEventListener('change', (event) => {
    $('#caption-text').value = captionOverrides[event.target.value] ?? captions[event.target.value] ?? '';
  });
  $('#caption-text').addEventListener('input', (event) => {
    captionOverrides[$('#caption-platform').value] = event.target.value;
  });

  $('#schedule-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const clipId = Number($('#schedule-clip-id').value);
    const platforms = platformValues(form);
    if (!platforms.length) return message('Choose at least one platform.', 'error');
    const when = $('#schedule-time').value;
    if (!when) return message('Choose a date and time.', 'error');
    const overrides = { ...captionOverrides };
    if ($('#caption-text').value.trim()) overrides[$('#caption-platform').value] = $('#caption-text').value;
    try {
      const result = await request('/api/social/schedule', {
        method: 'POST',
        body: JSON.stringify({
          clip_id: clipId,
          platforms,
          scheduled_for: new Date(when).toISOString(),
          captions: overrides,
        }),
      });
      message(`Scheduled ${result.created.length} platform post${result.created.length === 1 ? '' : 's'}.`, 'success');
      $('#schedule-panel').hidden = true;
      await load();
    } catch (error) {
      message(error.message, 'error');
    }
  });

  $('#release-window-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const platforms = platformValues(form);
    const guest = $('#window-guest').value;
    if (!guest || !platforms.length) return message('Choose a guest and at least one platform.', 'error');
    const target = $('#window-message');
    target.textContent = 'Scheduling…';
    try {
      const result = await request('/api/social/schedule-window', {
        method: 'POST',
        body: JSON.stringify({
          guest_name: guest,
          platforms,
          start_date: $('#window-start').value || undefined,
        }),
      });
      target.textContent = `Scheduled ${result.clips_scheduled} clips for ${result.guest} (${result.window[0]} – ${result.window[result.window.length - 1]}).`;
      await load();
    } catch (error) {
      target.textContent = error.message;
    }
  });

  $('#social-queue').addEventListener('click', async (event) => {
    const button = event.target.closest('[data-cancel-post]');
    if (!button) return;
    try {
      await request('/api/social/posts/cancel', {
        method: 'POST',
        body: JSON.stringify({ post_id: Number(button.dataset.cancelPost) }),
      });
      message('Post cancelled.', 'success');
      await load();
    } catch (error) {
      message(error.message, 'error');
    }
  });



function renderAmplification(payload) {
  const target = document.getElementById("amplification-opportunities");
  if (!target) return;
  const items = payload?.opportunities || [];
  if (!items.length) {
    target.innerHTML = '<div class="insights-empty"><strong>No opportunities yet</strong><p>Episode-level reach evidence is still being collected.</p></div>';
    return;
  }
  const draftsById = Object.fromEntries(items.map((item) => [String(item.episode_id), item.drafts || {}]));
  const platforms = [["linkedin", "LinkedIn"], ["x", "X thread"], ["instagram", "Instagram"], ["facebook", "Facebook"], ["threads", "Threads"], ["bluesky", "Bluesky"], ["newsletter", "Newsletter"], ["youtube", "YouTube"], ["guest_co_promotion", "Guest kit"]];
  const publishingReady = Boolean(payload?.publishing_configured ?? payload?.publishing_webhook_configured);
  const best = payload?.best_platform;
  const auto = payload?.autopublish || {};
  const queue = payload?.publish_status || {};
  const queueCounts = queue.counts || {};
  const autoLabel = auto.enabled
    ? (auto.publishing_configured
      ? `Auto-publish ON · score ${auto.min_score}+ · ${auto.daily_limit}/day · ${(auto.allowed_platforms || []).join(", ")}`
      : "Auto-publish ON but waiting for a publishing connector")
    : "Auto-publish OFF";
  const connectorLabel = auto.bundle_social_configured
    ? "Bundle.social connected"
    : (auto.webhook_configured ? "Publishing webhook connected" : "No publishing connector configured");
  const queueLabel = `Queued ${Number(queueCounts.queued || 0)} · Sent ${Number(queueCounts.sent || 0)} · Failed ${Number(queueCounts.failed || 0)} · ${connectorLabel}`;
  const recentPosts = (queue.recent || []).slice(0, 3).map((item) => {
    const label = `${item.platform}: ${item.provider_status || item.status}`;
    const link = item.provider_permalink
      ? ` <a class="inline-link" href="${escape(item.provider_permalink)}" target="_blank" rel="noopener">view</a>`
      : "";
    const error = item.last_error ? ` — ${escape(item.last_error)}` : "";
    return `<span>${escape(label)}${link}${error}</span>`;
  }).join(" · ");
  target.innerHTML = `<div class="amplification-status"><span class="status-chip ${auto.enabled ? (auto.publishing_configured ? "success" : "warning") : "neutral"}">${escape(autoLabel)}</span><span class="field-hint">${escape(queueLabel)}</span>${recentPosts ? `<p class="field-hint">${recentPosts}</p>` : ""}</div><div class="amplification-grid">${items.map((item) => {
    const clicks = Object.entries(item.clicks || {}).map(([platform, count]) => `${platform}: ${count}`).join(" · ");
    const clickLine = item.click_total ? `${item.click_total} tracked click${item.click_total === 1 ? "" : "s"}${clicks ? ` · ${clicks}` : ""}` : "No tracked clicks yet";
    return `<article class="amplification-card"><header><div><p class="eyebrow">${item.measurement_status === "measured" ? "Measured opportunity" : "Measurement needed"}</p><h3>${escape(item.title)}</h3><p>${escape(item.guest_name || "Guest not linked")}</p></div><span class="amplification-score" aria-label="Opportunity score">${Number(item.score)}</span></header><p class="amplification-action"><strong>${escape(item.action)}</strong></p><p>${escape(item.reason)}</p><p class="field-hint">${escape(item.category || "Uncategorised")} · released ${escape(String(item.release_date || "").slice(0, 10) || "unknown")} · ${Number(item.provider_count || 0)} measured provider${Number(item.provider_count) === 1 ? "" : "s"} · ${escape(clickLine)}</p><div class="amplification-actions">${platforms.map(([key, label]) => `<button type="button" class="ghost-button" data-copy-amplification="${key}" data-label="Copy ${label}" data-episode="${item.episode_id}">Copy ${label}</button>`).join("")}<a class="ghost-button" href="/api/amplification/${item.episode_id}/quote-card.png?platform=instagram" download>Quote card</a></div>${publishingReady ? `<div class="amplification-publish"><label>Publish to connected channel<select data-publish-platform="${item.episode_id}">${[["linkedin","LinkedIn"],["x","X"],["instagram","Instagram"],["facebook","Facebook"],["threads","Threads"],["bluesky","Bluesky"]].map(([key, label]) => `<option value="${key}">${label}</option>`).join("")}</select></label><button type="button" class="secondary-button" data-publish-amplification="${item.episode_id}">Send approved draft</button></div>` : ''}<details class="amplification-preview"><summary>Preview the LinkedIn draft</summary><pre>${escape((item.drafts || {}).linkedin || "")}</pre></details></article>`;
  }).join("")}</div><p class="field-hint">${escape(best ? `Best tracked channel so far: ${best.platform} (${best.clicks} click${best.clicks === 1 ? "" : "s"}). ` : "")}${escape(payload.guardrails?.requires_human_approval ? "Nothing is posted automatically. Review, edit, and publish through your approved channel." : "")}</p>`;
  target.querySelectorAll("[data-copy-amplification]").forEach((button) => {
    button.addEventListener("click", async () => {
      const text = draftsById[button.dataset.episode]?.[button.dataset.copyAmplification] || "";
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        button.textContent = "Copied";
        window.setTimeout(() => { button.textContent = button.dataset.label || "Copy"; }, 1500);
      } catch (error) {
        button.textContent = "Copy failed";
      }
    });
  });
  target.querySelectorAll("[data-publish-amplification]").forEach((button) => {
    button.addEventListener("click", async () => {
      const episodeId = button.dataset.publishAmplification;
      const platform = button.closest(".amplification-card")?.querySelector("[data-publish-platform]")?.value;
      const text = draftsById[String(episodeId)]?.[platform] || "";
      if (!platform || !text) return;
      if (!window.confirm(`Send the ${platform} draft to the publishing webhook? This is the approval step.`)) return;
      button.disabled = true;
      button.textContent = "Sending…";
      try {
        await request("/api/amplification/publish", {
          method: "POST",
          body: JSON.stringify({episode_id: Number(episodeId), platform, text}),
        });
        button.textContent = "Accepted";
      } catch (error) {
        button.textContent = "Send failed";
        window.setTimeout(() => { button.textContent = "Send approved draft"; button.disabled = false; }, 2500);
      }
    });
  });
}

async function loadAmplification() {
  const target = document.getElementById("amplification-opportunities");
  if (!target) return;
  try {
    renderAmplification(await request("/api/amplification/opportunities?limit=8"));
  } catch (error) {
    target.textContent = error.message;
  }
}

document.getElementById("amplification-refresh")?.addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  button.textContent = "Refreshing…";
  await loadAmplification();
  button.disabled = false;
  button.textContent = "Refresh opportunities";
});
  renderAccountFields();
  load().catch((error) => {
    $('#clip-grid').textContent = `Could not load Social Studio: ${error.message}`;
  });
})();
