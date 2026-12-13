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

  async function load() {
    library = await request('/api/social/library');
    renderStats();
    renderGuestOptions();
    renderClips();
    renderQueue();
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

  load().catch((error) => {
    $('#clip-grid').textContent = `Could not load Social Studio: ${error.message}`;
  });
})();
