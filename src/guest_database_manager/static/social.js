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
    if (!response.ok) {
      const error = new Error(payload.error || `Request failed (${response.status})`);
      error.payload = payload;
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  function message(text, tone = '') {
    const target = $('#social-message');
    if (!target) return;
    target.textContent = text;
    target.className = `message ${tone}`.trim();
  }

  const PUBLISH_PLATFORMS = ['instagram', 'tiktok', 'youtube', 'facebook', 'threads', 'linkedin', 'bluesky', 'x'];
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
      hint: 'Company Page only. Requires approved Community Management API access.',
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
  let queueFilter = 'upcoming';
  let queueLimit = 24;

  function isHeldPost(post) {
    return Boolean(post) && post.status === 'scheduled' && String(post.last_error || '').startsWith('Holding ');
  }

  function platformLabel(platform) {
    return labels[platform] || platform || 'Unknown platform';
  }

  function platformMark(platform) {
    return platformMarks[platform] || String(platform || 'MT').slice(0, 2).toUpperCase();
  }

  function platformMarkHtml(platform, extraClass = '') {
    const key = String(platform || '').toLowerCase();
    return `<span class="platform-mark ${extraClass}" data-platform="${escape(key)}" aria-hidden="true">${escape(platformMark(key))}</span>`;
  }

  function platformName(platform) {
    const key = String(platform || '').toLowerCase();
    return CONNECT_PLATFORMS[key]?.label || platformLabel(key);
  }

  function localDateKey(value) {
    const date = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
  }

  function sameLocalDay(a, b) {
    return localDateKey(a) === localDateKey(b);
  }

  function dayLabel(value) {
    const date = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(date.getTime())) return '—';
    const today = new Date();
    const tomorrow = new Date(today);
    tomorrow.setDate(today.getDate() + 1);
    if (sameLocalDay(date, today)) return 'Today';
    if (sameLocalDay(date, tomorrow)) return 'Tomorrow';
    return date.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
  }

  function formatTime(value) {
    const date = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(date.getTime())) return '—';
    return date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  }

  function friendlyHeldError(error) {
    const text = plainText(error || '');
    const match = text.match(/^Holding (.+?) post until .+? is connected/i);
    if (match) return `${match[1]} is not connected yet — this post will publish automatically once it is.`;
    return text;
  }

  function chip(text, tone = 'neutral') {
    const span = document.createElement('span');
    span.className = `status-chip ${tone}`;
    span.textContent = text;
    return span;
  }

  function renderStats() {
    const queue = library.queue || [];
    const scheduled = queue.filter((post) => post.status === 'scheduled');
    const held = scheduled.filter(isHeldPost);
    const actionable = scheduled.filter((post) => !isHeldPost(post));
    const failed = queue.filter((post) => post.status === 'failed');
    const set = (selector, value) => {
      const target = $(selector);
      if (target) target.textContent = value;
    };
    set('#stat-scheduled', number(actionable.length));
    const scheduledNote = $('#stat-scheduled-note');
    if (scheduledNote) {
      scheduledNote.textContent = held.length
        ? `+ ${number(held.length)} held for connection`
        : 'posts ready to publish';
    }
    set('#stat-accounts', number(accountState.accounts.length));
    const accountNote = $('#stat-accounts-note');
    if (accountNote) {
      const missing = accountState.supported.filter((name) => !accountState.connected.has(name));
      accountNote.textContent = missing.length
        ? `${number(missing.length)} platform${missing.length === 1 ? '' : 's'} still to connect`
        : 'all supported platforms connected';
    }
    const attention = Number(heldCount || 0) + failed.length;
    set('#stat-attention', number(attention));
    const attentionNote = $('#stat-attention-note');
    if (attentionNote) {
      const parts = [];
      if (heldCount) parts.push(`${number(heldCount)} clip decision${heldCount === 1 ? '' : 's'}`);
      if (failed.length) parts.push(`${number(failed.length)} failed post${failed.length === 1 ? '' : 's'}`);
      attentionNote.textContent = parts.length ? parts.join(' · ') : 'nothing waiting';
    }
  }

  function nextScheduled() {
    const posts = (library.queue || [])
      .filter((post) => post.status === 'scheduled' && post.scheduled_for && !isHeldPost(post))
      .sort((a, b) => new Date(a.scheduled_for) - new Date(b.scheduled_for));
    return posts[0] || null;
  }

  function renderNextPost() {
    const post = nextScheduled();
    const held = (library.queue || []).filter(isHeldPost);
    const when = $('#stat-next-when');
    const value = $('#stat-next');
    if (!post) {
      if (value) value.textContent = held.length ? 'Waiting on accounts' : 'Nothing queued';
      if (when) {
        when.textContent = held.length
          ? `${number(held.length)} held post${held.length === 1 ? '' : 's'} waiting for a connection.`
          : 'Autopilot will book the next clip automatically.';
      }
      return;
    }
    const date = new Date(post.scheduled_for);
    if (value) value.textContent = dayLabel(date);
    if (when) {
      when.textContent = `${formatTime(date)} · ${post.guest_name || 'Mirror Talk'} · ${platformLabel(post.platform)}`;
    }
  }

  function renderHero() {
    const target = $('#hero-status');
    if (!target) return;
    target.replaceChildren();
    const queue = library.queue || [];
    const heldScheduled = queue.filter(isHeldPost);
    const failedPosts = queue.filter((post) => post.status === 'failed');
    const connected = accountState.accounts.length;
    target.append(
      chip(connected ? `Autopilot running · ${connected} account${connected === 1 ? '' : 's'}` : 'Autopilot paused — connect an account', connected ? 'success' : 'warning'),
    );
    const post = nextScheduled();
    if (post) {
      const date = new Date(post.scheduled_for);
      target.append(chip(`Next publish: ${dayLabel(date)} at ${formatTime(date)} · ${platformLabel(post.platform)}`));
    } else {
      target.append(chip('No post scheduled yet'));
    }
    if (heldScheduled.length) {
      const platforms = [...new Set(heldScheduled.map((item) => platformLabel(item.platform)))].join(', ');
      target.append(chip(`${number(heldScheduled.length)} held — waiting on ${platforms}`, 'warning'));
    }
    if (failedPosts.length) {
      target.append(chip(`${number(failedPosts.length)} failed post${failedPosts.length === 1 ? '' : 's'}`, 'danger'));
    }
    if (Number(heldCount || 0)) {
      target.append(chip(`${number(heldCount)} clip${heldCount === 1 ? '' : 's'} need${heldCount === 1 ? 's' : ''} a guest`, 'warning'));
    }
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

  function clipDisplayState(clip) {
    if (clip.review_status === 'archive') return 'archive';
    if (Number(clip.scheduled_count || 0) > 0) return 'scheduled';
    if (Number(clip.posted_count || 0) > 0) return 'published';
    return clip.status === 'ready' ? 'ready' : 'local';
  }

  function clipCard(clip) {
    const short = Number(clip.duration_seconds) <= 180;
    const archived = clip.review_status === 'archive';
    const ready = clip.status === 'ready' && Boolean(clip.bundle_upload_id);
    const scheduled = Number(clip.scheduled_count || 0);
    const held = Number(clip.held_count || 0);
    const posted = Number(clip.posted_count || 0);
    const failed = Number(clip.failed_count || 0);
    const state = clipDisplayState(clip);
    const heldPlatforms = [...new Set((library.queue || [])
      .filter((post) => Number(post.clip_id) === Number(clip.id) && isHeldPost(post))
      .map((post) => platformLabel(post.platform)))];
    let next = 'Autopilot books this clip when its release week opens.';
    if (archived) {
      next = 'Archive clip — not in the shorts folder, so it is never posted automatically.';
    } else if (clip.next_post_at) {
      next = `Next scheduled post: ${formatDate(clip.next_post_at)}`;
    } else if (held > 0) {
      next = `Held for ${heldPlatforms.join(', ') || 'a disconnected account'} — publishes automatically when connected.`;
    } else if (posted > 0 && scheduled === 0) {
      next = 'All scheduled posts for this clip are published.';
    } else if (!short) {
      next = 'Longer than 3 minutes — excluded from automatic publishing.';
    }
    const labelsByState = {archive: 'Archive', scheduled: 'Scheduled', published: 'Published', ready: 'Ready', local: 'Needs media'};
    const tone = archived ? 'archive' : state === 'published' ? 'posted' : state === 'scheduled' ? (held && held === scheduled ? 'held' : 'ready') : state === 'ready' ? 'ready' : 'local';
    const metaItems = [
      {text: `${Number(clip.duration_seconds || 0).toFixed(1)}s`},
      {text: `${String(clip.width || '—')}×${String(clip.height || '—')}`},
      {text: short ? 'Short clip' : 'Too long'},
      scheduled ? {text: `${number(scheduled)} scheduled`} : null,
      held ? {text: `${number(held)} held`, className: 'meta-warning'} : null,
      posted ? {text: `${number(posted)} published`} : null,
      failed ? {text: `${number(failed)} failed`, className: 'meta-danger'} : null,
    ];
    const meta = metaItems.filter(Boolean).map((item) => `<span${item.className ? ` class="${item.className}"` : ''}>${escape(item.text)}</span>`).join('');
    const hint = archived
      ? 'Move the file into the shorts folder to bring it back.'
      : (short ? (ready ? '' : 'Autopilot stages and publishes this clip automatically.') : 'Longer than 3 minutes — never posted.');
    return `<article class="clip-card" data-clip="${clip.id}" data-search="${escape(`${clip.guest_name} ${clip.topic} ${clip.source_filename}`.toLowerCase())}" data-guest="${escape(clip.guest_name || '')}" data-status="${escape(state)}">
      <header><div><p class="eyebrow">${escape(clip.guest_name || clip.initials || 'Unassigned')}</p><h3>${escape(clip.topic)}</h3><p>${escape(clip.source_filename)}</p></div><span class="clip-status ${escape(tone)}">${escape(labelsByState[state] || state)}</span></header>
      <div class="clip-meta">${meta}</div>
      <p class="field-hint">${escape(next)}</p>
      <div class="clip-actions">${!archived && short ? `<button class="secondary-button" type="button" data-schedule-clip="${clip.id}">Schedule manually</button>` : `<span class="field-hint">${escape(hint)}</span>`}</div>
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
      const statusMatch = !status || (!archived && clipDisplayState(clip) === status);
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
    const allRows = [...(library.queue || [])];
    const upcoming = allRows.filter((post) => post.status === 'scheduled' || post.status === 'sending');
    const postedRows = allRows.filter((post) => post.status === 'posted');
    const failedRows = allRows.filter((post) => post.status === 'failed');
    const attentionRows = allRows.filter((post) => post.status === 'failed' || post.status === 'cancelled');
    const heldRows = upcoming.filter(isHeldPost);
    const byAscending = (a, b) => new Date(a.scheduled_for) - new Date(b.scheduled_for);
    const byDescending = (a, b) => new Date(b.scheduled_for) - new Date(a.scheduled_for);
    let rows;
    if (queueFilter === 'posted') rows = [...postedRows].sort(byDescending);
    else if (queueFilter === 'attention') rows = [...attentionRows].sort(byDescending);
    else if (queueFilter === 'all') rows = [...allRows].sort(byAscending);
    else rows = [...upcoming].sort(byAscending);
    document.querySelectorAll('[data-queue-filter]').forEach((button) => {
      const active = button.dataset.queueFilter === queueFilter;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    const target = $('#social-queue');
    const summary = $('#queue-summary');
    if (summary) {
      const parts = [`${number(upcoming.length)} upcoming`];
      if (heldRows.length) parts.push(`${number(heldRows.length)} held`);
      if (failedRows.length) parts.push(`${number(failedRows.length)} failed`);
      summary.textContent = parts.join(' · ');
      summary.className = `status-chip ${failedRows.length ? 'danger' : heldRows.length ? 'warning' : 'success'}`;
    }
    const requeueFailed = $('#queue-requeue-failed');
    if (requeueFailed) {
      requeueFailed.hidden = failedRows.length === 0;
      requeueFailed.textContent = `Requeue failed (${number(failedRows.length)})`;
    }
    const more = $('#queue-more');
    if (!rows.length) {
      if (more) more.hidden = true;
      const emptyText = queueFilter === 'attention'
        ? 'No failed or cancelled posts — the queue is healthy.'
        : queueFilter === 'posted'
          ? 'No published posts yet.'
          : 'Nothing scheduled yet. Autopilot fills this as soon as a guest week opens.';
      target.innerHTML = `<p class="stack-empty">${escape(emptyText)}</p>`;
      return;
    }
    if (more) more.hidden = rows.length <= queueLimit;
    const shown = rows.slice(0, queueLimit);
    const groups = new Map();
    shown.forEach((post) => {
      const key = localDateKey(post.scheduled_for) || 'unscheduled';
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(post);
    });
    const dayHeading = (key) => {
      if (key === 'unscheduled') return 'Unscheduled';
      const date = new Date(`${key}T12:00:00`);
      const label = dayLabel(date);
      const prefix = label === 'Today' || label === 'Tomorrow' ? `${label} · ` : '';
      return `${prefix}${date.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' })}`;
    };
    target.innerHTML = [...groups.entries()].map(([day, posts]) => `<section class="queue-group"><h3 class="queue-day">${escape(dayHeading(day))} <span class="field-hint">${posts.length} post${posts.length === 1 ? '' : 's'}</span></h3>${posts.map((post) => {
      const held = isHeldPost(post);
      const statusKey = held ? 'held' : post.status;
      const statusLabel = held ? 'Held'
        : post.status === 'posted' ? 'Published'
          : post.status === 'scheduled' ? 'Scheduled'
            : post.status === 'sending' ? 'Publishing'
              : post.status === 'cancelled' ? 'Cancelled'
                : post.status === 'failed' ? 'Failed'
                  : post.status;
      const note = post.last_error
        ? `<span class="queue-note${held ? ' is-held' : ''}">${escape(held ? friendlyHeldError(post.last_error) : plainText(post.last_error))}</span>`
        : '';
      const link = post.provider_permalink
        ? `<a class="inline-link" href="${escape(post.provider_permalink)}" target="_blank" rel="noopener">View post</a>`
        : '';
      const deliveries = Array.isArray(post.deliveries) ? post.deliveries : [];
      const deliveryHtml = deliveries.length
        ? `<div class="queue-deliveries">${deliveries.map((delivery) => {
          const failed = delivery.status === 'failed';
          const label = delivery.account_label || (delivery.provider === 'buffer' ? 'Buffer' : 'Account');
          const retry = failed && delivery.account_id !== null && delivery.account_id !== undefined
            ? `<button class="queue-retry-button" type="button" data-retry-delivery="${post.id}" data-account-id="${delivery.account_id}" title="${escape(delivery.error || 'Retry this account')}">Retry ${escape(label)}</button>`
            : '';
          return `<span class="delivery-chip ${failed ? 'failed' : 'posted'}" title="${escape(delivery.error || '')}">${escape(label)} · ${escape(failed ? 'failed' : delivery.status)}</span>${retry}`;
        }).join('')}</div>`
        : '';
      const action = post.status === 'scheduled'
        ? `<button class="ghost-button" type="button" data-cancel-post="${post.id}">Cancel</button>`
        : post.status === 'failed'
          ? `<button class="ghost-button" type="button" data-requeue-post="${post.id}">Requeue</button>`
          : '';
      return `<article class="queue-row${held ? ' is-held' : ''}">
        <div class="queue-time"><strong>${escape(formatTime(post.scheduled_for))}</strong><span>${escape(dayLabel(post.scheduled_for))}</span></div>
        <div class="queue-main">
          <div class="queue-heading">${platformMarkHtml(post.platform)}<div><strong>${escape(post.topic || 'Mirror Talk clip')}</strong><small>${escape(post.guest_name || 'Mirror Talk')} · ${escape(platformLabel(post.platform))}</small></div></div>
          <div class="queue-meta"><span class="queue-status ${escape(statusKey)}">${escape(statusLabel)}</span>${link}${note}</div>
          ${deliveryHtml}
        </div>
        <div class="queue-action">${action}</div>
      </article>`;
    }).join('')}</section>`).join('');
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

  function showSubstackStepUp(message = '') {
    const wrap = $('#connect-wrap');
    const panel = $('#substack-stepup');
    const input = $('#substack-stepup-code');
    const status = $('#substack-stepup-status');
    if (wrap) wrap.hidden = false;
    if (panel) panel.hidden = false;
    if ($('#substack-stepup-message')) $('#substack-stepup-message').textContent = message || 'Enter the confirmation code from Substack.';
    if (input) input.value = '';
    if (status) status.textContent = '';
    input?.focus();
  }

  function openConnectForm(platform, force = false, accountLabel = '') {
    const wrap = $('#connect-wrap');
    const form = $('#account-form');
    const toggle = $('#connect-toggle');
    const stepup = $('#substack-stepup');
    if (stepup) stepup.hidden = true;
    if (!wrap || !form) return;
    let available = accountState.supported.filter(
      (name) => !accountState.connected.has(name) && !CONNECT_PLATFORMS[name]?.oauth,
    );
    if (force && platform && !CONNECT_PLATFORMS[platform]?.oauth && !available.includes(platform)) {
      available = [platform, ...available];
    }
    if (!available.length) return;
    wrap.hidden = false;
    form.hidden = false;
    toggle?.setAttribute('aria-expanded', 'true');
    const select = $('#account-platform');
    select.innerHTML = available.map((name) =>
      `<option value="${escape(name)}">${escape(CONNECT_PLATFORMS[name]?.label || name)}</option>`
    ).join('');
    select.value = platform && available.includes(platform) ? platform : available[0];
    renderAccountFields();
    const labelInput = form.querySelector('[name="account_label"]');
    if (labelInput && force && accountLabel) labelInput.value = accountLabel;
    labelInput?.focus();
  }

  function updateConnectAvailability() {
    const wrap = $('#connect-wrap');
    const note = $('#accounts-note');
    const select = $('#account-platform');
    const available = accountState.supported.filter(
      (name) => !accountState.connected.has(name) && !CONNECT_PLATFORMS[name]?.oauth,
    );
    const missing = accountState.supported.filter((name) => !accountState.connected.has(name));
    if (select) {
      select.innerHTML = available.map((name) => `<option value="${name}">${escape(CONNECT_PLATFORMS[name]?.label || name)}</option>`).join('');
    }
    if (wrap) wrap.hidden = available.length === 0;
    if (note) {
      if (!missing.length) {
        note.textContent = 'All supported platforms are connected. If a session expires, reconnect it from the cards above.';
      } else {
        const missingNames = missing.map((name) => platformName(name)).join(', ');
        note.textContent = available.length
          ? `Not connected yet: ${missingNames}. Connect OAuth platforms from their cards, or use Connect another platform for token or session accounts.`
          : `Not connected yet: ${missingNames}. Use the cards above to connect.`;
      }
    }
  }

  function renderAccounts(payload) {
    accountState = {
      accounts: payload.accounts || [],
      supported: payload.supported || Object.keys(CONNECT_PLATFORMS),
      connected: new Set((payload.accounts || []).map((account) => account.platform)),
    };
    const grid = $('#social-accounts');
    const sessionReconnectPlatforms = new Set(['substack', 'medium', 'flipboard', 'reddit']);
    const cards = accountState.accounts.map((account) => {
      const canDisconnect = account.id !== null && account.id !== undefined && account.provider !== 'buffer';
      const needsReconnect = account.status !== 'connected';
      const config = CONNECT_PLATFORMS[account.platform] || {};
      const canRefreshSession = sessionReconnectPlatforms.has(account.platform);
      const reconnectAction = (needsReconnect || canRefreshSession) && account.id !== null && account.id !== undefined
        ? (
          config.oauth
            ? `<a class="secondary-button" href="/api/social/connect/${escape(config.oauth)}">Reconnect</a>`
            : `<button class="secondary-button" type="button" data-connect-platform="${escape(account.platform)}" data-connect-label="${escape(account.account_label || '')}" data-reconnect="true">Reconnect</button>`
        )
        : '';
      const substackConfirm = account.platform === 'substack' && !needsReconnect
        ? `<button class="secondary-button" type="button" data-substack-stepup="start">Confirm identity</button>`
        : '';
      return `<article class="platform-card connected" data-platform-card="${escape(account.platform)}">
      <div class="platform-card-head">${platformMarkHtml(account.platform)}<span class="platform-name"><strong>${escape(platformName(account.platform))}</strong><small>${escape(account.username || account.account_label)}</small></span></div>
      <div class="platform-actions"><span class="status-chip ${needsReconnect ? 'warning' : 'success'}">${escape(account.status === 'connected' ? 'Connected' : account.status)}</span>${reconnectAction}${substackConfirm}${canDisconnect ? `<button class="ghost-button" type="button" data-delete-account="${account.id}">Disconnect</button>` : ''}</div>
    </article>`;
    });
    const available = accountState.supported.filter((name) => !accountState.connected.has(name));
    const connectCards = available.map((name) => {
      const config = CONNECT_PLATFORMS[name] || {};
      const action = config.oauth
        ? `<a class="secondary-button" href="/api/social/connect/${escape(config.oauth)}">Connect</a>`
        : `<button class="secondary-button" type="button" data-connect-platform="${escape(name)}">Connect</button>`;
      return `<article class="platform-card available" data-platform-card="${escape(name)}">
      <div class="platform-card-head">${platformMarkHtml(name)}<span class="platform-name"><strong>${escape(config.label || name)}</strong><small>${escape(config.hint || 'Not connected')}</small></span></div>
      <div class="platform-actions">${action}</div>
    </article>`;
    });
    const sections = [];
    if (cards.length) {
      sections.push(`<div class="account-group-title"><span>Connected</span><span>${number(cards.length)}</span></div>`, ...cards);
    }
    if (connectCards.length) {
      sections.push(`<div class="account-group-title"><span>Available to connect</span><span>${number(connectCards.length)}</span></div>`, ...connectCards);
    }
    grid.innerHTML = sections.length
      ? sections.join('')
      : '<p class="stack-empty">No platforms available yet.</p>';
    const summary = $('#accounts-summary');
    if (summary) {
      summary.textContent = accountState.accounts.length
        ? `${number(accountState.accounts.length)} account${accountState.accounts.length === 1 ? '' : 's'} connected`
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
        ? `${held.length} clip${held.length === 1 ? '' : 's'} need${held.length === 1 ? 's' : ''} a guest`
        : events.length ? 'No clip decisions waiting' : 'No clips scanned yet';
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
    const queue = library.queue || [];
    const upcoming = queue
      .filter((post) => post.status === 'scheduled' && post.scheduled_for && !isHeldPost(post))
      .sort((a, b) => new Date(a.scheduled_for) - new Date(b.scheduled_for));
    const heldPosts = queue.filter(isHeldPost);
    let heldNote = '';
    if (heldPosts.length) {
      const platforms = [...new Set(heldPosts.map((post) => platformLabel(post.platform)))].join(', ');
      heldNote = `<p class="next-held-note"><span class="status-chip warning">${number(heldPosts.length)} held</span><span>${escape(`${number(heldPosts.length)} post${heldPosts.length === 1 ? '' : 's'} waiting for ${platforms} to be connected — ${heldPosts.length === 1 ? 'it' : 'they'} will publish automatically after reconnecting.`)}</span></p>`;
    }
    if (!upcoming.length) {
      target.innerHTML = `<p class="stack-empty">No actionable posts are scheduled yet. New release-week clips appear here automatically.</p>${heldNote}`;
      return;
    }
    const shown = upcoming.slice(0, 3);
    const remaining = upcoming.length - shown.length;
    target.innerHTML = `<div class="next-heading"><span>Next actionable posts</span>${remaining ? `<span class="field-hint">+${number(remaining)} more in the queue</span>` : ''}</div>
      <ol class="next-list">${shown.map((post, index) => {
        const date = new Date(post.scheduled_for);
        return `<li class="next-item${index === 0 ? ' is-next' : ''}">
          <div class="next-time"><strong>${escape(formatTime(date))}</strong><span>${escape(dayLabel(date))}</span></div>
          ${platformMarkHtml(post.platform)}
          <div class="next-body"><strong>${escape(post.topic || 'Mirror Talk clip')}</strong><small>${escape(post.guest_name || 'Mirror Talk')} · ${escape(platformLabel(post.platform))}</small></div>
          ${index === 0 ? '<span class="status-chip success">Next up</span>' : ''}
        </li>`;
      }).join('')}</ol>${heldNote}`;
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
      const stepUp = error.payload?.substack_step_up;
      if (stepUp?.required) {
        showSubstackStepUp(stepUp.message || error.message);
      }
    }
  });

  $('#substack-stepup-submit')?.addEventListener('click', async () => {
    const code = $('#substack-stepup-code')?.value.trim() || '';
    const status = $('#substack-stepup-status');
    if (!code) {
      if (status) status.textContent = 'Enter the confirmation code Substack sent you.';
      return;
    }
    if (status) status.textContent = 'Verifying confirmation code…';
    try {
      const result = await request('/api/social/substack/reauthenticate', {
        method: 'POST',
        body: JSON.stringify({ action: 'complete', code }),
      });
      if (status) status.textContent = result.message || 'Substack publishing access confirmed.';
      await loadAccounts();
    } catch (error) {
      if (status) status.textContent = error.message;
    }
  });

  $('#social-accounts').addEventListener('click', async (event) => {
    const stepUpButton = event.target.closest('[data-substack-stepup]');
    if (stepUpButton) {
      showSubstackStepUp('Checking Substack publishing access…');
      try {
        const result = await request('/api/social/substack/reauthenticate', {
          method: 'POST',
          body: JSON.stringify({ action: 'start' }),
        });
        if (!result.required) {
          const status = $('#substack-stepup-status');
          if (status) status.textContent = result.message || 'Substack publishing access is already confirmed.';
          $('#substack-stepup')?.setAttribute('hidden', '');
        } else {
          showSubstackStepUp(result.message || 'Enter the confirmation code from Substack.');
          const status = $('#substack-stepup-status');
          if (status) {
            status.textContent = result.method === 'totp'
              ? 'Enter the code from your authenticator app.'
              : (result.email ? `Code sent to ${result.email}.` : 'Check your email for the confirmation code.');
          }
        }
      } catch (error) {
        showSubstackStepUp(error.message);
      }
      return;
    }
    const connect = event.target.closest('[data-connect-platform]');
    if (connect) {
      openConnectForm(
        connect.dataset.connectPlatform,
        connect.dataset.reconnect === 'true',
        connect.dataset.connectLabel || '',
      );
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
  const amplificationPanel = document.getElementById('amplification-panel');
  const amplificationParams = new URLSearchParams(location.search);
  const amplificationEpisode = amplificationParams.get('episode_id');
  if (amplificationPanel && (amplificationEpisode || location.hash === '#amplification')) {
    requestedAmplificationEpisode = amplificationEpisode || null;
    amplificationPanel.open = true;
    if (!amplificationEpisode) amplificationPanel.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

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
      const sourceLabel = {
        weekday_learned: 'Learned by weekday + adjacent hours',
        platform_learned: 'Pooled platform evidence',
        daypart_learned: 'Daypart evidence',
        prior: 'Audience prior',
      };
      target.innerHTML = `<p class="field-hint">${escape(payload.evidence_note || '')} · ${escape(payload.timezone || '')}${payload.audience_profile?.note ? ` — ${escape(payload.audience_profile.note)}` : ''} · ${Number(payload.learned_slots || 0)}/${Number(payload.model_rows || 0)} learned slots</p><div class="timing-grid">${platforms.map((item) => `<article class="timing-card"><p class="eyebrow">${escape(labels[item.platform] || item.platform)}${item.timezone ? ` · ${escape(item.timezone)}` : ''}</p><h3>${escape(item.local_time || '')} <small>local</small></h3><p class="field-hint">${escape(sourceLabel[item.source] || item.source)} · ${escape(item.confidence)}${Number(item.samples || 0) ? ` · ${Number(item.samples)} measured` : ''}${Number(item.effective_samples || 0) ? ` · ${Number(item.effective_samples).toFixed(1)} effective` : ''}</p><p>${escape(item.reason || '')}</p><details><summary>Next 7 days</summary><ul>${(item.week_ahead || []).map((day) => `<li>${escape(day.date)} · ${escape(day.local_time)} · ${escape(sourceLabel[day.source] || day.source)}</li>`).join('')}</ul></details></article>`).join('')}</div>`;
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
  $('#queue-filters')?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-queue-filter]');
    if (!button) return;
    queueFilter = button.dataset.queueFilter || 'upcoming';
    queueLimit = 24;
    renderQueue();
  });
  $('#queue-more')?.addEventListener('click', () => {
    queueLimit += 24;
    renderQueue();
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
    const retry = event.target.closest('[data-retry-delivery]');
    if (retry) {
      retry.disabled = true;
      try {
        const result = await request('/api/social/deliveries/retry', {
          method: 'POST',
          body: JSON.stringify({
            post_id: Number(retry.dataset.retryDelivery),
            account_id: Number(retry.dataset.accountId),
          }),
        });
        message(`Retry queued for ${Number(result.queued || 1)} account.`, 'success');
        await load();
      } catch (error) {
        retry.disabled = false;
        message(error.message, 'error');
      }
      return;
    }
    const requeue = event.target.closest('[data-requeue-post]');
    if (requeue) {
      requeue.disabled = true;
      try {
        const result = await request('/api/social/posts/requeue', {
          method: 'POST',
          body: JSON.stringify({ post_ids: [Number(requeue.dataset.requeuePost)] }),
        });
        const count = Number(result.counts?.requeued || 0);
        message(count ? `Post requeued and rescheduled to the next available slot.` : 'Post was not requeued.', count ? 'success' : 'error');
        await load();
      } catch (error) {
        requeue.disabled = false;
        message(error.message, 'error');
      }
      return;
    }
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

  $('#queue-requeue-failed')?.addEventListener('click', async (event) => {
    const button = event.currentTarget;
    if (!window.confirm('Requeue every failed post? Duplicate failed attempts are cancelled and posts are rescheduled to the next available slots.')) return;
    button.disabled = true;
    try {
      const result = await request('/api/social/posts/requeue', {
        method: 'POST',
        body: JSON.stringify({}),
      });
      const counts = result.counts || {};
      message(`Requeued ${Number(counts.requeued || 0)} · cancelled ${Number(counts.cancelled || 0)} duplicates · skipped ${Number(counts.skipped || 0)}.`, 'success');
      await load();
    } catch (error) {
      button.disabled = false;
      message(error.message, 'error');
    }
  });



const AMPLIFICATION_PLATFORMS = [["linkedin", "LinkedIn"], ["instagram", "Instagram"], ["facebook", "Facebook"], ["threads", "Threads"], ["x", "X"], ["bluesky", "Bluesky"], ["tiktok", "TikTok"], ["youtube", "YouTube"], ["pinterest", "Pinterest"], ["tumblr", "Tumblr"], ["mastodon", "Mastodon"], ["reddit", "Reddit"], ["medium", "Medium"], ["substack", "Substack"], ["flipboard", "Flipboard"], ["telegram", "Telegram"], ["discord", "Discord"], ["wordpress", "Blog"], ["newsletter", "Newsletter"], ["guest_co_promotion", "Guest kit"]];
const CAROUSEL_PLATFORMS = [["instagram", "Instagram"], ["linkedin", "LinkedIn"], ["facebook", "Facebook"], ["threads", "Threads"], ["tiktok", "TikTok"], ["x", "X"], ["bluesky", "Bluesky"], ["pinterest", "Pinterest"], ["tumblr", "Tumblr"], ["mastodon", "Mastodon"], ["reddit", "Reddit"], ["medium", "Medium"], ["substack", "Substack"], ["flipboard", "Flipboard"], ["telegram", "Telegram"], ["discord", "Discord"]];
let amplificationDrafts = {};
let requestedAmplificationEpisode = null;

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

function formatBlockerKind(kind) {
  const labels = {
    identity_step_up: "Identity confirmation required",
    linkedin_api_access: "LinkedIn Company Page via Buffer",
    linkedin_buffer: "LinkedIn Company Page via Buffer",
    account_action_required: "Account action required",
  };
  return labels[kind] || String(kind || "Blocked").replaceAll("_", " ");
}

function renderAmplification(payload, failedPayload = {}) {
  const target = document.getElementById("amplification-opportunities");
  if (!target) return;
  const items = payload?.opportunities || [];
  const failedPosts = failedPayload?.posts || [];
  const blockedPosts = failedPayload?.blocked || [];
  const failedHtml = `${failedPosts.length
    ? `<details class="amplification-failed" open><summary><strong>${failedPosts.length} failed post${failedPosts.length === 1 ? "" : "s"}</strong><span class="field-hint"> Retrying keeps the queue reliable; fix the connection if the reason says Reconnect.</span></summary><div class="amp-failed-actions"><button type="button" class="secondary-button" data-retry-all-failed>Retry all failed</button></div><div class="amp-failed-list">${failedPosts.map((post) => `<article class="amp-failed-row"><div><strong>#${Number(post.id)} · Episode ${Number(post.episode_id)} · ${escape(post.platform)}</strong><p class="field-hint">${escape(String(post.failure_kind || "unknown"))} · attempts ${Number(post.attempts || 0)} · ${escape(plainText(post.last_error) || "No provider message")}</p></div><button type="button" class="ghost-button" data-retry-failed="${Number(post.id)}">Retry</button></article>`).join("")}</div></details>`
    : ""}${blockedPosts.length
    ? `<details class="amplification-failed is-blocked" open><summary><strong>${blockedPosts.length} waiting on external access</strong><span class="field-hint"> These posts are safely queued and will publish once the blocker clears; no retry is needed yet.</span></summary><div class="amp-failed-list">${blockedPosts.map((post) => `<article class="amp-failed-row"><div><strong>#${Number(post.id)} · Episode ${Number(post.episode_id)} · ${escape(post.platform)} · ${escape(String(post.provider_status || "HELD"))}</strong><p class="field-hint">${escape(formatBlockerKind(post.blocker_kind))} · ${escape(plainText(post.last_error) || "Waiting on provider access")}</p><p class="field-hint">${escape(post.guidance || "")}</p></div></article>`).join("")}</div></details>`
    : ""}`;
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
    return `<article class="amplification-card" data-episode-id="${episodeId}"><header><div><p class="eyebrow">${item.measurement_status === "measured" ? "Measured opportunity" : "Measurement needed"}</p><h3>${escape(plainText(item.title))}</h3><p>${escape(plainText(item.guest_name) || "Guest not linked")}</p></div><span class="amplification-score" aria-label="Opportunity score">${Number(item.score)}</span></header><p class="amplification-action"><strong>${escape(plainText(item.action))}</strong></p><p>${escape(plainText(item.reason))}</p><p class="field-hint">${escape(plainText(item.category) || "Uncategorised")} · released ${escape(String(item.release_date || "").slice(0, 10) || "unknown")} · ${Number(item.provider_count || 0)} measured provider${Number(item.provider_count) === 1 ? "" : "s"} · ${escape(clickLine)}</p>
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
  if (requestedAmplificationEpisode) {
    const requestedId = String(requestedAmplificationEpisode);
    const focusedCard = [...target.querySelectorAll(".amplification-card")].find(
      (card) => card.dataset.episodeId === requestedId
    );
    if (focusedCard) {
      focusedCard.classList.add("is-focused");
      requestAnimationFrame(() => focusedCard.scrollIntoView({ behavior: "smooth", block: "center" }));
    }
    requestedAmplificationEpisode = null;
  }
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
        : state === 'denied' ? `${label} authorization did not complete. Check that the app has API access approved, then try again from the account card.`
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
