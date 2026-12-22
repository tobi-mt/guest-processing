(() => {
  const $ = (selector) => document.querySelector(selector);
  const csrf = () => decodeURIComponent((document.cookie.match(/(?:^|;\s*)dashboard_csrf=([^;]+)/) || [])[1] || "");
  const escape = (value) => String(value ?? '').replace(/[&<>'"]/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[char]));
  const number = (value) => Number(value || 0).toLocaleString();
  const plainText = (value) => {
    let text = String(value ?? '');
    const decoder = document.createElement('textarea');
    const decode = (input) => { decoder.innerHTML = input; return decoder.value; };
    text = decode(text);
    text = text.replace(/<\s*(script|style)[^>]*>[\s\S]*?<\s*\/\s*\1\s*>/gi, '');
    text = text.replace(/<\s*br\s*\/?\s*>/gi, '\n')
      .replace(/<\s*li(?:\s[^>]*)?>/gi, '\n• ')
      .replace(/<\s*\/\s*(p|div|li|ul|ol|h[1-6]|blockquote|section|article|header|footer|tr)\s*>/gi, '\n\n')
      .replace(/<[^>]*>/g, '');
    text = decode(text).replace(/<[^>]*>/g, '');
    return text.replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim();
  };
  const labels = {
    instagram: 'Instagram', tiktok: 'TikTok', youtube: 'YouTube Shorts', facebook: 'Facebook',
    threads: 'Threads', linkedin: 'LinkedIn', bluesky: 'Bluesky', x: 'X',
    pinterest: 'Pinterest', tumblr: 'Tumblr', mastodon: 'Mastodon',
    reddit: 'Reddit', medium: 'Medium', substack: 'Substack',
    flipboard: 'Flipboard', telegram: 'Telegram', discord: 'Discord',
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

  const PUBLISH_PLATFORMS = ['instagram', 'tiktok', 'youtube', 'facebook', 'threads', 'linkedin', 'bluesky'];
  const CONNECT_PLATFORMS = {
    bluesky: {
      label: 'Bluesky',
      mark: 'BS',
      fields: [
        ['identifier', 'Bluesky handle', 'mirrortalk.bsky.social'],
        ['app_password', 'App password', 'xxxx-xxxx-xxxx-xxxx'],
      ],
    },
    youtube: {
      label: 'YouTube',
      mark: 'YT',
      oauth: 'youtube',
    },
    facebook: {
      label: 'Facebook Page',
      mark: 'FB',
      oauth: 'facebook',
    },
    instagram: {
      label: 'Instagram',
      mark: 'IG',
      oauth: 'facebook',
    },
    threads: {
      label: 'Threads',
      mark: 'TH',
      oauth: 'threads',
    },
    linkedin: {
      label: 'LinkedIn',
      mark: 'LI',
      oauth: 'linkedin',
    },
    pinterest: {
      label: 'Pinterest',
      mark: 'PIN',
      oauth: 'pinterest',
    },
    tumblr: {
      label: 'Tumblr',
      mark: 'TB',
      oauth: 'tumblr',
    },
    mastodon: {
      label: 'Mastodon',
      mark: 'MA',
      oauth: 'mastodon',
    },
    reddit: {
      label: 'Reddit',
      mark: 'RD',
      fields: [
        ['session_cookie', 'Reddit session cookie', 'Cookie header from old.reddit.com'],
        ['subreddit', 'Subreddit or profile (optional)', 'u_Only-Podcast'],
      ],
    },
    telegram: {
      label: 'Telegram',
      mark: 'TG',
      fields: [
        ['bot_token', 'Bot token', '123456789:AA... from @BotFather'],
        ['chat_id', 'Chat ID or @channel', '@mirrortalk'],
      ],
    },
    discord: {
      label: 'Discord',
      mark: 'DC',
      fields: [
        ['webhook_url', 'Channel webhook URL', 'https://discord.com/api/webhooks/...'],
      ],
    },
    medium: {
      label: 'Medium',
      mark: 'MD',
      fields: [
        ['session_cookie', 'Medium session cookie', 'sid=...; xsrf=...'],
      ],
    },
    substack: {
      label: 'Substack',
      mark: 'SU',
      fields: [
        ['publication', 'Publication subdomain', 'mirrortalk'],
        ['session_cookie', 'Substack session cookie', 'substack.sid=...'],
      ],
    },
    flipboard: {
      label: 'Flipboard',
      mark: 'FL',
      fields: [
        ['magazine_id', 'Magazine ID', 'flipboard/mag-...:m:<your user id>'],
        ['magazine_url', 'Magazine URL (optional)', 'https://flipboard.com/@...'],
        ['session_cookie', 'Flipboard session cookie', 'sid=...'],
      ],
    },
    wordpress: {
      label: 'WordPress',
      mark: 'WP',
      publishing: false,
      fields: [
        ['base_url', 'Site URL', 'https://mirrortalkpodcast.com'],
        ['username', 'WordPress username', ''],
        ['app_password', 'Application password', ''],
      ],
    },
  };
  const platformMarks = { instagram: 'IG', tiktok: 'TT', youtube: 'YT', facebook: 'FB', threads: 'TH', linkedin: 'LI', bluesky: 'BS', x: 'X', pinterest: 'PIN', tumblr: 'TB', mastodon: 'MA', reddit: 'RD', telegram: 'TG', discord: 'DC', medium: 'MD', substack: 'SU', flipboard: 'FL', wordpress: 'WP' };
  let accountState = { accounts: [], supported: [], connected: new Set() };
  let heldCount = 0;

  function chip(text, tone = 'neutral') {
    const span = document.createElement('span');
    span.className = `status-chip ${tone}`;
    span.textContent = text;
    return span;
  }

  function renderStats() {
    const stats = library.stats || {};
    const set = (selector, value) => {
      const target = $(selector);
      if (target) target.textContent = value;
    };
    set('#stat-scheduled', number(stats.scheduled));
    set('#stat-accounts', number(accountState.accounts.length));
  }

  function nextScheduled() {
    const posts = (library.queue || [])
      .filter((post) => post.status === 'scheduled' && post.scheduled_for)
      .sort((a, b) => new Date(a.scheduled_for) - new Date(b.scheduled_for));
    return posts[0] || null;
  }

  function renderNextPost() {
    const post = nextScheduled();
    const when = $('#stat-next-when');
    const value = $('#stat-next');
    if (!post) {
      if (value) value.textContent = 'Nothing queued';
      if (when) when.textContent = 'Autopilot will book the next clip automatically.';
      return;
    }
    const date = new Date(post.scheduled_for);
    if (value) {
      value.textContent = date.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
    }
    if (when) {
      when.textContent = `${date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })} · ${post.guest_name || 'Mirror Talk'} · ${labels[post.platform] || post.platform}`;
    }
  }

  function renderHero() {
    const target = $('#hero-status');
    if (!target) return;
    target.replaceChildren();
    const waiting = Number((library.stats || {}).failed || 0) + heldCount;
    const connected = accountState.accounts.length;
    target.append(
      chip(connected ? `Autopilot active · ${connected} account${connected === 1 ? '' : 's'}` : 'Autopilot waiting for a platform', connected ? 'success' : 'warning'),
      chip(`${number((library.stats || {}).scheduled)} queued`),
    );
    const post = nextScheduled();
    if (post) {
      const date = new Date(post.scheduled_for);
      target.append(chip(`Next ${date.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })} · ${date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}`));
    }
    if (waiting) target.append(chip(`${waiting} waiting for you`, 'warning'));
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
    const short = Number(clip.duration_seconds) <= 180;
    const archived = clip.review_status === 'archive';
    const ready = clip.status === 'ready' && Boolean(clip.bundle_upload_id);
    const next = archived
      ? 'Not in the shorts folder — never posted automatically.'
      : (clip.next_post_at ? `Next ${formatDate(clip.next_post_at)}` : 'Autopilot books this clip when its week opens.');
    const scheduled = Number(clip.scheduled_count || 0) > 0;
    const label = archived ? 'Archive' : scheduled ? 'Scheduled' : clip.status === 'ready' ? 'Ready' : 'Auto';
    const tone = archived ? 'archive' : scheduled || clip.status === 'ready' ? 'ready' : 'local';
    const hint = archived
      ? 'Move the file into the shorts folder to bring it back.'
      : (short ? (ready ? '' : 'Autopilot stages and publishes this clip automatically.') : 'Longer than 3 minutes — never posted.');
    return `<article class="clip-card" data-clip="${clip.id}" data-search="${escape(`${clip.guest_name} ${clip.topic} ${clip.source_filename}`.toLowerCase())}" data-guest="${escape(clip.guest_name || '')}" data-status="${escape(archived ? 'archive' : clip.status)}">
      <header><div><p class="eyebrow">${escape(clip.guest_name || clip.initials || 'Unassigned')}</p><h3>${escape(clip.topic)}</h3><p>${escape(clip.source_filename)}</p></div><span class="clip-status ${escape(tone)}">${escape(label)}</span></header>
      <div class="clip-meta"><span>${Number(clip.duration_seconds || 0).toFixed(1)}s</span><span>${escape(String(clip.width || ''))}×${escape(String(clip.height || ''))}</span><span>${short ? 'Short clip' : 'Too long — excluded'}</span><span>${number(clip.scheduled_count)} scheduled</span></div>
      <p class="field-hint">${escape(next)}</p>
      <div class="clip-actions">${!archived && short ? `<button class="primary-button" type="button" data-schedule-clip="${clip.id}">Schedule</button>` : `<span class="field-hint">${escape(hint)}</span>`}</div>
    </article>`;
  }

  let clipLimit = 24;
  let showArchive = false;

  function filteredClips() {
    const query = $('#clip-search').value.trim().toLowerCase();
    const guest = $('#clip-guest').value;
    const status = $('#clip-status').value;
    return (library.clips || []).filter((clip) => {
      const haystack = `${clip.guest_name || ''} ${clip.topic || ''} ${clip.source_filename || ''}`.toLowerCase();
      const archived = clip.review_status === 'archive';
      if (archived && !showArchive) return false;
      const statusMatch = !status || (!archived && clip.status === status);
      return (!query || haystack.includes(query))
        && (!guest || clip.guest_name === guest)
        && statusMatch;
    });
  }

  function renderClips() {
    const grid = $('#clip-grid');
    const list = filteredClips();
    const shown = list.slice(0, clipLimit);
    grid.innerHTML = shown.length
      ? shown.map(clipCard).join('')
      : '<p class="stack-empty">No clips match these filters. Clear the search or guest filter, or show archived clips to see more.</p>';
    const count = $('#clip-count');
    if (count) {
      const stats = library.stats || {};
      const active = number(stats.active ?? 0);
      const archived = number(stats.archived ?? 0);
      count.textContent = list.length
        ? `Showing ${number(shown.length)} of ${number(list.length)} clips · ${active} active · ${archived} archived`
        : `${active} active · ${archived} archived`;
    }
    const more = $('#clip-more');
    if (more) more.hidden = list.length <= clipLimit;
  }

  function applyFilters() {
    clipLimit = 24;
    renderClips();
  }

  function renderQueue() {
    const rows = [...(library.queue || [])].sort((a, b) => new Date(a.scheduled_for) - new Date(b.scheduled_for));
    const target = $('#social-queue');
    const summary = $('#queue-summary');
    const scheduled = rows.filter((post) => post.status === 'scheduled').length;
    const failed = rows.filter((post) => post.status === 'failed').length;
    if (summary) {
      summary.textContent = failed
        ? `${number(scheduled)} scheduled · ${number(failed)} failed`
        : `${number(scheduled)} scheduled`;
      summary.className = `status-chip ${failed ? 'danger' : 'neutral'}`;
    }
    if (!rows.length) {
      target.innerHTML = '<p class="stack-empty">Nothing scheduled yet. Autopilot fills this as soon as a guest week opens.</p>';
      return;
    }
    const groups = new Map();
    rows.slice(0, 60).forEach((post) => {
      const key = String(post.scheduled_for || '').slice(0, 10);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(post);
    });
    target.innerHTML = [...groups.entries()].map(([day, posts]) => {
      const heading = day ? new Date(`${day}T12:00:00`).toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' }) : 'Unscheduled';
      return `<section class="queue-group"><h3 class="queue-day">${escape(heading)} <span class="field-hint">${posts.length} post${posts.length === 1 ? '' : 's'}</span></h3>${posts.map((post) => `<article class="queue-row"><div><strong>${escape(post.topic)}</strong><small>${escape(post.guest_name || '')} · ${escape(labels[post.platform] || post.platform)} · ${formatDate(post.scheduled_for)}</small><div class="queue-meta"><span class="queue-status ${escape(post.status)}">${escape(post.status)}</span>${post.provider_permalink ? `<a class="inline-link" href="${escape(post.provider_permalink)}" target="_blank" rel="noopener">View post</a>` : ''}${post.last_error ? `<span>${escape(post.last_error)}</span>` : ''}</div></div><div>${post.status === 'scheduled' ? `<button class="ghost-button" type="button" data-cancel-post="${post.id}">Cancel</button>` : ''}</div></article>`).join('')}</section>`;
    }).join('');
  }

  function renderPlatformChecks(containerId) {
    const container = document.getElementById(containerId);
    if (!container) return;
    const connected = accountState.connected;
    container.innerHTML = PUBLISH_PLATFORMS.map((platform) => {
      const isConnected = connected.has(platform);
      return `<label class="platform-check ${isConnected ? '' : 'unavailable'}"><input type="checkbox" name="platform" value="${platform}" ${isConnected ? 'checked' : 'disabled'}> ${escape(labels[platform])}${isConnected ? '' : ' <small>connect first</small>'}</label>`;
    }).join('');
  }

  function renderAccountFields() {
    const select = $('#account-platform');
    const platform = select.value;
    const config = CONNECT_PLATFORMS[platform] || { fields: [] };
    $('#account-fields').innerHTML = config.fields.map(([name, label, placeholder]) =>
      `<label>${escape(label)}<input name="${name}" placeholder="${escape(placeholder)}" ${name === 'app_password' ? 'type="password"' : ''} required></label>`
    ).join('');
  }

  function openConnectForm(platform) {
    const wrap = $('#connect-wrap');
    const form = $('#account-form');
    const toggle = $('#connect-toggle');
    if (!wrap || !form) return;
    const available = accountState.supported.filter(
      (name) => !accountState.connected.has(name) && !CONNECT_PLATFORMS[name]?.oauth,
    );
    if (!available.length) return;
    wrap.hidden = false;
    form.hidden = false;
    toggle?.setAttribute('aria-expanded', 'true');
    const select = $('#account-platform');
    select.value = platform && available.includes(platform) ? platform : available[0];
    renderAccountFields();
    form.querySelector('[name="account_label"]')?.focus();
  }

  function updateConnectAvailability() {
    const wrap = $('#connect-wrap');
    const note = $('#accounts-note');
    const select = $('#account-platform');
    const available = accountState.supported.filter(
      (name) => !accountState.connected.has(name) && !CONNECT_PLATFORMS[name]?.oauth,
    );
    if (select) {
      select.innerHTML = available.map((name) => `<option value="${name}">${escape(CONNECT_PLATFORMS[name]?.label || name)}</option>`).join('');
    }
    if (wrap) wrap.hidden = available.length === 0;
    if (note) {
      const future = PUBLISH_PLATFORMS.filter((name) => !accountState.supported.includes(name) && !accountState.connected.has(name));
      note.textContent = available.length
        ? `Connect ${available.map((name) => CONNECT_PLATFORMS[name]?.label || name).join(' or ')} with the button above.${future.length ? ` More platforms are coming next: ${future.map((name) => labels[name]).join(', ')}.` : ''}`
        : `Every supported platform is connected.${future.length ? ` Coming next: ${future.map((name) => labels[name]).join(', ')}.` : ''}`;
    }
  }

  function renderAccounts(payload) {
    accountState = {
      accounts: payload.accounts || [],
      supported: payload.supported || Object.keys(CONNECT_PLATFORMS),
      connected: new Set((payload.accounts || []).map((account) => account.platform)),
    };
    const grid = $('#social-accounts');
    const cards = accountState.accounts.map((account) => `<article class="platform-card connected">
      <div class="platform-card-head"><span class="platform-mark">${escape(platformMarks[account.platform] || account.platform.slice(0, 2).toUpperCase())}</span><span class="platform-name"><strong>${escape(CONNECT_PLATFORMS[account.platform]?.label || account.platform)}</strong><small>${escape(account.username || account.account_label)}</small></span></div>
      <div class="platform-actions"><span class="status-chip success">${escape(account.status === 'connected' ? 'Connected' : account.status)}</span><button class="ghost-button" type="button" data-delete-account="${account.id}">Disconnect</button></div>
    </article>`);
    const available = accountState.supported.filter((name) => !accountState.connected.has(name));
    const connectCards = available.map((name) => {
      const config = CONNECT_PLATFORMS[name] || {};
      const action = config.oauth
        ? `<a class="secondary-button" href="/api/social/connect/${escape(config.oauth)}">Connect</a>`
        : `<button class="secondary-button" type="button" data-connect-platform="${escape(name)}">Connect</button>`;
      return `<article class="platform-card">
      <div class="platform-card-head"><span class="platform-mark">${escape(platformMarks[name] || name.slice(0, 2).toUpperCase())}</span><span class="platform-name"><strong>${escape(config.label || name)}</strong><small>Not connected</small></span></div>
      <div class="platform-actions">${action}</div>
    </article>`;
    });
    const metaCard = '';
    grid.innerHTML = cards.length || connectCards.length
      ? [...cards, ...connectCards].join('')
      : '<p class="stack-empty">No platforms available yet.</p>';
    const summary = $('#accounts-summary');
    if (summary) {
      summary.textContent = accountState.accounts.length
        ? `${accountState.accounts.length} connected`
        : 'None connected';
      summary.className = `status-chip ${accountState.accounts.length ? 'success' : 'warning'}`;
    }
    updateConnectAvailability();
    renderPlatformChecks('window-platforms');
    renderPlatformChecks('schedule-platforms');
  }

  async function loadAutopilot() {
    try {
      const payload = await request('/api/social/ingest?limit=12');
      const held = payload.held || [];
      const events = payload.events || [];
      heldCount = held.length;
      const summary = $('#autopilot-summary');
      summary.textContent = held.length
        ? `${held.length} waiting for you`
        : events.length ? 'Every clip matched' : 'No clips scanned yet';
      summary.className = `status-chip ${held.length ? 'warning' : 'success'}`;
      const attention = $('#stat-attention');
      if (attention) attention.textContent = number(held.length);
      const guests = Object.keys(library.guests || {}).sort((a, b) => a.localeCompare(b));
      $('#autopilot-held').innerHTML = held.length
        ? held.map((clip) => `<article class="review-row"><div><strong>${escape(clip.source_filename)}</strong><small>${escape(clip.guest_name || 'Guest unknown')} · ${Number(clip.duration_seconds || 0).toFixed(0)}s · needs a guest before it can post</small></div><div class="review-actions"><label class="visually-labeled">Guest<select data-assign-select="${clip.id}"><option value="">Choose guest</option>${guests.map((guest) => `<option value="${escape(guest)}"${guest === clip.guest_name ? ' selected' : ''}>${escape(guest)}</option>`).join('')}</select></label><button class="secondary-button" type="button" data-assign-clip="${clip.id}">Assign &amp; schedule</button></div></article>`).join('')
        : '<p class="stack-empty">Nothing is waiting. Autopilot will flag a clip here when it cannot match it.</p>';
      const seen = new Set();
      const latest = events.filter((event) => {
        if (seen.has(event.source_filename)) return false;
        seen.add(event.source_filename);
        return true;
      }).slice(0, 5);
      $('#autopilot-events').innerHTML = latest.length
        ? latest.map((event) => `<article class="activity-row"><div><strong>${escape(event.source_filename)}</strong><br><small>${escape(event.reason || '')}</small></div><span class="queue-status ${event.status === 'rejected' ? 'failed' : event.status === 'duplicate' ? 'scheduled' : 'posted'}">${escape(event.status)}</span></article>`).join('')
        : '<p class="stack-empty">No intake activity yet.</p>';
      renderTimeline();
      renderHero();
      renderStats();
    } catch (error) {
      $('#autopilot-summary').textContent = 'Intake unavailable';
    }
  }

  function renderTimeline() {
    const target = $('#autopilot-next');
    if (!target) return;
    const upcoming = (library.queue || [])
      .filter((post) => post.status === 'scheduled' && post.scheduled_for)
      .sort((a, b) => new Date(a.scheduled_for) - new Date(b.scheduled_for));
    if (!upcoming.length) {
      target.textContent = 'No posts booked yet. The next guest week fills this automatically.';
      return;
    }
    const first = upcoming[0];
    const date = new Date(first.scheduled_for);
    const when = `${date.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })} at ${date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}`;
    const remaining = upcoming.length - 1;
    target.textContent = `Next: ${when} — ${first.topic} with ${first.guest_name || 'Mirror Talk'} on ${labels[first.platform] || first.platform}.${remaining ? ` ${remaining} more post${remaining === 1 ? '' : 's'} queued below.` : ''}`;
  }

  async function loadAccounts() {
    renderAccounts(await request('/api/social/accounts'));
    renderStats();
    renderHero();
  }

  $('#connect-toggle')?.addEventListener('click', () => {
    const form = $('#account-form');
    if (form.hidden) openConnectForm($('#account-platform').value);
    else {
      form.hidden = true;
      $('#connect-toggle').setAttribute('aria-expanded', 'false');
    }
  });

  $('#window-toggle')?.addEventListener('click', () => {
    const form = $('#release-window-form');
    const button = $('#window-toggle');
    form.hidden = !form.hidden;
    button.setAttribute('aria-expanded', String(!form.hidden));
    if (!form.hidden) $('#window-guest').focus();
  });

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
      form.hidden = true;
      $('#connect-toggle')?.setAttribute('aria-expanded', 'false');
      await loadAccounts();
      await loadAutopilot();
    } catch (error) {
      target.textContent = error.message;
    }
  });

  $('#social-accounts').addEventListener('click', async (event) => {
    const connect = event.target.closest('[data-connect-platform]');
    if (connect) {
      openConnectForm(connect.dataset.connectPlatform);
      return;
    }
    const button = event.target.closest('[data-delete-account]');
    if (!button) return;
    if (!window.confirm('Disconnect this account? Scheduled posts keep their queue but cannot publish until it is reconnected.')) return;
    try {
      await request(`/api/social/accounts/${button.dataset.deleteAccount}`, { method: 'DELETE' });
      await loadAccounts();
    } catch (error) {
      message(error.message, 'error');
    }
  });

  document.querySelector('.panel-collapsible')?.addEventListener('toggle', (event) => {
    if (event.currentTarget.open) loadAmplification();
  });

  $('#social-accounts').addEventListener('click', (event) => {
    if (!event.target.closest('[data-open-guide]')) return;
    const guide = document.getElementById('setup-guide');
    if (!guide) return;
    guide.open = true;
    guide.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });

  $('#autopilot-held').addEventListener('click', async (event) => {
    const button = event.target.closest('[data-assign-clip]');
    if (!button) return;
    const row = button.closest('.review-row');
    const select = row?.querySelector('[data-assign-select]');
    const guest = select?.value;
    if (!guest) {
      select?.focus();
      return;
    }
    button.disabled = true;
    button.textContent = 'Assigning…';
    try {
      await request(`/api/social/clips/${button.dataset.assignClip}/assign`, {
        method: 'POST',
        body: JSON.stringify({ guest_name: guest }),
      });
      message(`Assigned to ${guest}. Autopilot booked the next open day.`, 'success');
      await load();
    } catch (error) {
      button.disabled = false;
      button.textContent = 'Assign & schedule';
      message(error.message, 'error');
    }
  });

  async function loadTimingIntelligence() {
    const target = $('#timing-intelligence');
    if (!target) return;
    try {
      const payload = await request('/api/social/timing');
      const platforms = payload.platforms || [];
      if (!platforms.length) {
        target.innerHTML = '<p class="empty-state">No timing model data yet.</p>';
        return;
      }
      const sourceLabel = {weekday_learned: 'Learned by weekday', platform_learned: 'Pooled platform evidence', prior: 'Audience prior'};
      target.innerHTML = `<p class="field-hint">${escape(payload.evidence_note || '')} · ${escape(payload.timezone || '')}${payload.audience_profile?.note ? ` — ${escape(payload.audience_profile.note)}` : ''} · ${Number(payload.learned_slots || 0)}/${Number(payload.model_rows || 0)} learned slots</p><div class="timing-grid">${platforms.map((item) => `<article class="timing-card"><p class="eyebrow">${escape(labels[item.platform] || item.platform)}</p><h3>${escape(item.local_time || '')} <small>local</small></h3><p class="field-hint">${escape(sourceLabel[item.source] || item.source)} · ${escape(item.confidence)}${Number(item.samples || 0) ? ` · ${Number(item.samples)} measured` : ''}</p><p>${escape(item.reason || '')}</p><details><summary>Next 7 days</summary><ul>${(item.week_ahead || []).map((day) => `<li>${escape(day.date)} · ${escape(day.local_time)} · ${escape(sourceLabel[day.source] || day.source)}</li>`).join('')}</ul></details></article>`).join('')}</div>`;
    } catch (error) {
      target.textContent = error.message;
    }
  }

  async function load() {
    library = await request('/api/social/library');
    renderStats();
    renderGuestOptions();
    renderClips();
    renderQueue();
    renderNextPost();
    await loadAccounts();
    await loadAutopilot();
    await loadTimingIntelligence();
  }

  async function openSchedule(clipId) {
    const clip = (library.clips || []).find((item) => String(item.id) === String(clipId));
    if (!clip) return;
    captions = {};
    captionOverrides = {};
    const data = await request(`/api/social/clips/${clipId}/captions`);
    captions = Object.fromEntries(Object.entries(data.drafts || {}).map(([key, value]) => [key, plainText(value)]));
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
  $('#clip-more')?.addEventListener('click', () => {
    clipLimit += 24;
    renderClips();
  });

  $('#archive-toggle')?.addEventListener('click', (event) => {
    showArchive = !showArchive;
    const button = event.currentTarget;
    button.setAttribute('aria-pressed', String(showArchive));
    button.textContent = showArchive ? 'Hide archived' : 'Show archived';
    clipLimit = 24;
    renderClips();
  });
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



const AMPLIFICATION_PLATFORMS = [["linkedin", "LinkedIn"], ["instagram", "Instagram"], ["facebook", "Facebook"], ["threads", "Threads"], ["x", "X"], ["bluesky", "Bluesky"], ["tiktok", "TikTok"], ["youtube", "YouTube"], ["pinterest", "Pinterest"], ["tumblr", "Tumblr"], ["mastodon", "Mastodon"], ["reddit", "Reddit"], ["medium", "Medium"], ["substack", "Substack"], ["flipboard", "Flipboard"], ["telegram", "Telegram"], ["discord", "Discord"], ["wordpress", "Blog"], ["newsletter", "Newsletter"], ["guest_co_promotion", "Guest kit"]];
const CAROUSEL_PLATFORMS = [["instagram", "Instagram"], ["linkedin", "LinkedIn"], ["facebook", "Facebook"], ["threads", "Threads"], ["tiktok", "TikTok"], ["x", "X"], ["bluesky", "Bluesky"], ["pinterest", "Pinterest"], ["tumblr", "Tumblr"], ["mastodon", "Mastodon"], ["reddit", "Reddit"], ["medium", "Medium"], ["substack", "Substack"], ["flipboard", "Flipboard"], ["telegram", "Telegram"], ["discord", "Discord"]];
let amplificationDrafts = {};

async function loadAmpCarousel(container) {
  if (!container) return;
  const episodeId = container.dataset.carouselEpisode;
  const platformSelect = container.querySelector("[data-carousel-platform]");
  const platform = platformSelect?.value || "instagram";
  const strip = container.querySelector("[data-carousel-strip]");
  const status = container.querySelector("[data-carousel-status]");
  if (!strip || !episodeId) return;
  const cacheKey = `${episodeId}:${platform}`;
  if (container.dataset.loadedKey === cacheKey) return;
  container.dataset.loadedKey = cacheKey;
  if (status) status.textContent = "Rendering carousel slides…";
  strip.innerHTML = "";
  try {
    const manifest = await request(`/api/amplification/${Number(episodeId)}/carousel?platform=${encodeURIComponent(platform)}`);
    const slides = manifest.slides || [];
    strip.innerHTML = slides.map((slide) => `<figure class="amp-slide">
      <img src="${escape(slide.image_path)}" alt="${escape(slide.alt_text || slide.label)}" loading="lazy" width="240" height="300">
      <figcaption><strong>${String(Number(slide.index) + 1).padStart(2, "0")}</strong> · ${escape(slide.label)}</figcaption>
      <a href="${escape(slide.image_path)}" download="mirror-talk-${escape(platform)}-${Number(episodeId)}-${Number(slide.index) + 1}.png">Download PNG</a>
    </figure>`).join("");
    const pack = manifest.media_pack || {};
    const packNote = pack.size
      ? `${Number(pack.size[0])}×${Number(pack.size[1])} · ${String(pack.format || '').replaceAll('_', ' ')} · ${String(pack.link_strategy || '').replaceAll('_', ' ')} link`
      : '';
    if (status) status.textContent = `${slides.length} slide${slides.length === 1 ? '' : 's'} · ${platformSelect?.selectedOptions?.[0]?.textContent || platform}${packNote ? ` · ${packNote}` : ''}`;
  } catch (error) {
    container.dataset.loadedKey = "";
    if (status) status.textContent = error.message || "Carousel preview unavailable.";
  }
}

function renderAmplification(payload, failedPayload = {}) {
  const target = document.getElementById("amplification-opportunities");
  if (!target) return;
  const items = payload?.opportunities || [];
  const failedPosts = failedPayload?.posts || [];
  const failedHtml = failedPosts.length
    ? `<details class="amplification-failed" open><summary><strong>${failedPosts.length} failed post${failedPosts.length === 1 ? "" : "s"}</strong><span class="field-hint"> Retrying keeps the queue reliable; fix the connection if the reason says Reconnect.</span></summary><div class="amp-failed-actions"><button type="button" class="secondary-button" data-retry-all-failed>Retry all failed</button></div><div class="amp-failed-list">${failedPosts.map((post) => `<article class="amp-failed-row"><div><strong>#${Number(post.id)} · Episode ${Number(post.episode_id)} · ${escape(post.platform)}</strong><p class="field-hint">${escape(String(post.failure_kind || "unknown"))} · attempts ${Number(post.attempts || 0)} · ${escape(plainText(post.last_error) || "No provider message")}</p></div><button type="button" class="ghost-button" data-retry-failed="${Number(post.id)}">Retry</button></article>`).join("")}</div></details>`
    : "";
  if (!items.length) {
    target.innerHTML = `${failedHtml}<div class="insights-empty"><strong>No opportunities yet</strong><p>Episode-level reach evidence is still being collected.</p></div>`;
    return;
  }
  amplificationDrafts = Object.fromEntries(items.map((item) => {
    const drafts = item.drafts || {};
    return [String(item.episode_id), Object.fromEntries(Object.entries(drafts).map(([key, value]) => [key, plainText(value)]))];
  }));
  const publishingReady = Boolean(payload?.publishing_configured ?? payload?.publishing_webhook_configured);
  const best = payload?.best_platform;
  const auto = payload?.autopublish || {};
  const queue = payload?.publish_status || {};
  const queueCounts = queue.counts || {};
  const packSize = auto.pack_mode ? "daily pack" : "post";
  const autoLabel = auto.enabled
    ? (auto.publishing_configured
      ? `Auto-publish ON · score ${auto.min_score}+ · ${auto.daily_limit} ${packSize}${Number(auto.daily_limit) === 1 ? "" : "s"}/day · ${(auto.allowed_platforms || []).join(", ")}`
      : "Auto-publish ON but waiting for a publishing connector")
    : "Auto-publish OFF";
  const directPlatforms = auto.direct_platforms || [];
  const bufferPlatforms = auto.buffer_platforms || [];
  const connectorLabel = auto.bundle_social_configured
    ? "Bundle.social connected"
    : (directPlatforms.length
      ? `Direct APIs: ${directPlatforms.join(", ")}${bufferPlatforms.length ? ` · Buffer: ${bufferPlatforms.join(", ")}` : ""}`
      : (bufferPlatforms.length
        ? `Buffer: ${bufferPlatforms.join(", ")}`
        : (auto.webhook_configured ? "Publishing webhook connected" : "No publishing connector configured")));
  const today = queue.today || {};
  const todayLabel = today.campaigns ? ` · Today: ${Number(today.campaigns)} pack${Number(today.campaigns) === 1 ? "" : "s"} (${Number(today.sent || 0)} sent)` : "";
  const queueLabel = `Queued ${Number(queueCounts.queued || 0)} · Sent ${Number(queueCounts.sent || 0)} · Failed ${Number(queueCounts.failed || 0)}${todayLabel} · ${connectorLabel}`;
  const recentPosts = (queue.recent || []).slice(0, 3).map((item) => {
    const label = `${item.platform}: ${item.provider_status || item.status}`;
    const link = item.provider_permalink
      ? ` <a class="inline-link" href="${escape(item.provider_permalink)}" target="_blank" rel="noopener">view</a>`
      : "";
    const error = item.last_error ? ` — ${escape(plainText(item.last_error))}` : "";
    return `<span>${escape(label)}${link}${error}</span>`;
  }).join(" · ");
  target.innerHTML = `${failedHtml}<div class="amplification-status"><span class="status-chip ${auto.enabled ? (auto.publishing_configured ? "success" : "warning") : "neutral"}">${escape(autoLabel)}</span><span class="field-hint">${escape(queueLabel)}</span>${recentPosts ? `<p class="field-hint">${recentPosts}</p>` : ""}</div><div class="amplification-grid">${items.map((item) => {
    const episodeId = Number(item.episode_id);
    const drafts = amplificationDrafts[String(item.episode_id)] || {};
    const clicks = Object.entries(item.clicks || {}).map(([platform, count]) => `${platform}: ${count}`).join(" · ");
    const clickLine = item.click_total ? `${item.click_total} tracked click${item.click_total === 1 ? "" : "s"}${clicks ? ` · ${clicks}` : ""}` : "No tracked clicks yet";
    const previewPlatforms = AMPLIFICATION_PLATFORMS.filter(([key]) => drafts[key]);
    const defaultPreview = previewPlatforms.some(([key]) => key === "instagram") ? "instagram" : (previewPlatforms[0]?.[0] || "linkedin");
    const coverSrc = `/api/amplification/${episodeId}/carousel/0.png?platform=instagram`;
    const draftOptions = previewPlatforms.map(([key, label]) => `<option value="${key}" ${key === defaultPreview ? "selected" : ""}>${escape(label)}</option>`).join("");
    const carouselOptions = CAROUSEL_PLATFORMS.map(([key, label]) => `<option value="${key}">${escape(label)}</option>`).join("");
    return `<article class="amplification-card"><header><div><p class="eyebrow">${item.measurement_status === "measured" ? "Measured opportunity" : "Measurement needed"}</p><h3>${escape(plainText(item.title))}</h3><p>${escape(plainText(item.guest_name) || "Guest not linked")}</p></div><span class="amplification-score" aria-label="Opportunity score">${Number(item.score)}</span></header><p class="amplification-action"><strong>${escape(plainText(item.action))}</strong></p><p>${escape(plainText(item.reason))}</p><p class="field-hint">${escape(plainText(item.category) || "Uncategorised")} · released ${escape(String(item.release_date || "").slice(0, 10) || "unknown")} · ${Number(item.provider_count || 0)} measured provider${Number(item.provider_count) === 1 ? "" : "s"} · ${escape(clickLine)}</p>
      <div class="amplification-media">
        <a class="amp-cover" href="${coverSrc}" target="_blank" rel="noopener" title="Open cover artwork"><img src="${coverSrc}" alt="Artwork cover for ${escape(plainText(item.title))}" loading="lazy" width="180" height="225"></a>
        <div class="amp-media-side">
          <p class="amp-media-title">Platform-tailored media pack</p>
          <p class="field-hint">Each network gets its own dimensions, slide count, link treatment, caption budget, and CTA. Choose a format below to preview and download its slides.</p>
          <details class="amp-carousel" data-carousel-episode="${episodeId}">
            <summary>Preview carousel slides</summary>
            <label class="amp-inline-field">Format<select data-carousel-platform>${carouselOptions}</select></label>
            <p class="field-hint" data-carousel-status>Open to render the slides.</p>
            <div class="amp-carousel-strip" data-carousel-strip></div>
          </details>
        </div>
      </div>
      <div class="amplification-actions">${AMPLIFICATION_PLATFORMS.map(([key, label]) => `<button type="button" class="ghost-button" data-copy-amplification="${key}" data-label="Copy ${label}" data-episode="${item.episode_id}">Copy ${label}</button>`).join("")}<a class="ghost-button" href="/api/amplification/${episodeId}/quote-card.png?platform=instagram" download="mirror-talk-${episodeId}-cover.png">Download cover</a></div>${publishingReady ? `<div class="amplification-publish"><label>Publish to connected channel<select data-publish-platform="${episodeId}">${[["linkedin","LinkedIn"],["instagram","Instagram"],["facebook","Facebook"],["threads","Threads"],["tiktok","TikTok"],["bluesky","Bluesky"],["x","X"],["youtube","YouTube Short"],["pinterest","Pinterest"],["tumblr","Tumblr"],["mastodon","Mastodon"],["reddit","Reddit"],["telegram","Telegram"],["discord","Discord"],["medium","Medium"],["substack","Substack"],["flipboard","Flipboard"],["wordpress","Blog gallery"]].map(([key, label]) => `<option value="${key}">${label}</option>`).join("")}</select></label><button type="button" class="secondary-button" data-publish-amplification="${episodeId}">Send approved draft</button><p class="field-hint">Sends the full carousel with its formatted caption.</p></div>` : ""}
      <details class="amplification-preview"><summary>Preview the plain-text draft</summary><label class="amp-inline-field">Platform<select data-preview-platform="${episodeId}">${draftOptions}</select></label><pre data-draft-preview="${episodeId}">${escape(drafts[defaultPreview] || "")}</pre></details></article>`;
  }).join("")}</div><p class="field-hint">${escape(best ? `Best tracked channel so far: ${best.platform} (${best.clicks} click${best.clicks === 1 ? "" : "s"}). ` : "")}${escape(payload.guardrails?.requires_human_approval ? "Nothing is posted automatically unless auto-publish is enabled. Review, edit, and publish through your approved channel." : "")}</p>`;
  target.querySelectorAll(".amp-carousel").forEach((details) => {
    details.addEventListener("toggle", () => { if (details.open) loadAmpCarousel(details); });
    details.querySelector("[data-carousel-platform]")?.addEventListener("change", () => loadAmpCarousel(details));
  });
  target.querySelectorAll("[data-preview-platform]").forEach((select) => {
    select.addEventListener("change", () => {
      const episodeId = select.dataset.previewPlatform;
      const pre = target.querySelector(`[data-draft-preview="${episodeId}"]`);
      if (pre) pre.textContent = amplificationDrafts[String(episodeId)]?.[select.value] || "";
    });
  });
  target.querySelectorAll("[data-copy-amplification]").forEach((button) => {
    button.addEventListener("click", async () => {
      const text = amplificationDrafts[String(button.dataset.episode)]?.[button.dataset.copyAmplification] || "";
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
      const text = amplificationDrafts[String(episodeId)]?.[platform] || "";
      if (!platform || !text) return;
      if (!window.confirm(`Publish the ${platform} draft with its full carousel? This is the approval step.`)) return;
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

function bindFailedPostActions(target) {
  target.querySelectorAll("[data-retry-failed]").forEach((button) => {
    button.addEventListener("click", async () => {
      const postId = Number(button.dataset.retryFailed);
      if (!window.confirm(`Retry failed post #${postId}?`)) return;
      button.disabled = true;
      button.textContent = "Queuing…";
      try {
        const result = await request("/api/amplification/retry", {
          method: "POST",
          body: JSON.stringify({ post_ids: [postId] }),
        });
        message(result.counts?.requeued ? `Post #${postId} queued again.` : "Post was not requeued.", "success");
        await loadAmplification();
      } catch (error) {
        message(error.message, "error");
        button.disabled = false;
        button.textContent = "Retry";
      }
    });
  });
  target.querySelector("[data-retry-all-failed]")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    if (!window.confirm("Retry every failed post? Duplicates and already-published posts are cancelled automatically.")) return;
    button.disabled = true;
    button.textContent = "Queuing…";
    try {
      const result = await request("/api/amplification/retry", {
        method: "POST",
        body: JSON.stringify({}),
      });
      message(`Requeued ${Number(result.counts?.requeued || 0)} · cancelled ${Number(result.counts?.cancelled || 0)}`, "success");
      await loadAmplification();
    } catch (error) {
      message(error.message, "error");
      button.disabled = false;
      button.textContent = "Retry all failed";
    }
  });
}

async function loadAmplification() {
  const target = document.getElementById("amplification-opportunities");
  if (!target) return;
  try {
    const [payload, failed] = await Promise.all([
      request("/api/amplification/opportunities?limit=8"),
      request("/api/amplification/failed?limit=50"),
    ]);
    renderAmplification(payload, failed);
    bindFailedPostActions(target);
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
  const connectResult = new URLSearchParams(location.search);
  const connectedPlatform = connectResult.get('connect');
  if (connectedPlatform) {
    const state = connectResult.get('state');
    const reason = connectResult.get('reason');
    const label = CONNECT_PLATFORMS[connectedPlatform]?.label || connectedPlatform;
    const tone = state === 'connected' ? 'success' : state === 'not_configured' || state === 'not_implemented' ? '' : 'error';
    message(
      state === 'connected' ? `${label} connected. Autopilot will include it from the next post.`
        : state === 'denied' ? `${label} authorization was cancelled.`
        : state === 'error' ? `${label} could not be connected.${reason ? ` ${reason}` : ' Try again from the accounts panel.'}`
        : `${label} is not configured yet.`,
      tone,
    );
  }
  renderAccountFields();
  load().catch((error) => {
    $('#clip-grid').textContent = `Could not load Social Studio: ${error.message}`;
  });
})();
