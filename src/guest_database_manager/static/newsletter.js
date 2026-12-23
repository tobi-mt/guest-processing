'use strict';

const $ = (id) => document.getElementById(id);
const messageBox = $('newsletter-message');

function csrfToken() {
  const match = document.cookie.match(/(?:^|; )dashboard_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : '';
}

function setMessage(text, isError = false) {
  messageBox.textContent = text || '';
  messageBox.classList.toggle('error', Boolean(isError));
}

async function api(path, options = {}) {
  const method = options.method || 'GET';
  const headers = { Accept: 'application/json' };
  if (method !== 'GET') {
    headers['Content-Type'] = 'application/json';
    headers['X-CSRF-Token'] = csrfToken();
  }
  const response = await fetch(path, {
    method,
    headers,
    credentials: 'same-origin',
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
  if (response.status === 401) {
    window.location.href = '/dashboard-login?next=%2Fnewsletter';
    throw new Error('Please sign in again.');
  }
  let payload = {};
  try { payload = await response.json(); } catch (_) { payload = {}; }
  if (!response.ok) throw new Error(payload.error || `Request failed (${response.status}).`);
  return payload;
}

function cell(row, text, tag = 'td') {
  const el = document.createElement(tag);
  el.textContent = text == null || text === '' ? '—' : String(text);
  row.appendChild(el);
  return el;
}

function table(columns, rows, emptyText) {
  const wrap = document.createElement('div');
  if (!rows.length) {
    const p = document.createElement('p');
    p.className = 'field-hint';
    p.textContent = emptyText;
    wrap.appendChild(p);
    return wrap;
  }
  const tableEl = document.createElement('table');
  tableEl.className = 'newsletter-table';
  const head = document.createElement('thead');
  const headRow = document.createElement('tr');
  columns.forEach((label) => {
    const th = document.createElement('th');
    th.textContent = label;
    headRow.appendChild(th);
  });
  head.appendChild(headRow);
  tableEl.appendChild(head);
  const body = document.createElement('tbody');
  rows.forEach((values) => {
    const tr = document.createElement('tr');
    values.forEach((value) => cell(tr, value));
    body.appendChild(tr);
  });
  tableEl.appendChild(body);
  wrap.appendChild(tableEl);
  return wrap;
}

function shortDate(value) {
  if (!value) return '';
  const date = new Date(String(value).replace(' ', 'T') + (String(value).includes('Z') || String(value).includes('+') ? '' : 'Z'));
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

function calendarDate(value) {
  if (!value) return '';
  const parts = String(value).split('-').map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) return String(value);
  const date = new Date(parts[0], parts[1] - 1, parts[2]);
  return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}

function formatPct(value) {
  return value == null ? '—' : `${value}%`;
}

const SOURCE_LABELS = {
  'guest-opt-in': 'Guest opt-in',
  'guest-profile': 'Guest profiles',
  'wordpress-import': 'WordPress import',
  'listen-page': 'Listen page',
};

function sourceLabel(value) {
  return SOURCE_LABELS[value] || String(value || 'Unknown').replaceAll('_', ' ').replaceAll('-', ' ');
}

function renderSummary(summary) {
  $('nl-active').textContent = String(summary.subscribers_active ?? 0);
  const sourceParts = Object.entries(summary.active_by_source || {}).map(([key, value]) => `${sourceLabel(key)}: ${value}`);
  $('nl-active-note').textContent = sourceParts.length ? sourceParts.join(' · ') : 'No active subscribers yet';
  $('nl-eligible').textContent = String(summary.eligible_recipients ?? 0);
  $('nl-suppressed').textContent = String(summary.suppressed_total ?? 0);
  $('nl-sender').textContent = summary.sender_configured ? 'Ready' : 'Not configured';
  $('nl-guest-note').textContent = `${summary.guests_opted_in ?? 0} explicit guest opt-ins on file`;
}

function analyticsCard(label, value, note) {
  const card = document.createElement('article');
  card.className = 'stat-card';
  const title = document.createElement('span');
  title.textContent = label;
  const strong = document.createElement('strong');
  strong.textContent = value;
  const small = document.createElement('small');
  small.textContent = note;
  card.append(title, strong, small);
  return card;
}

function renderAnalytics(analytics) {
  if (!analytics) return;
  const audience = analytics.audience || {};
  const guests = analytics.guest_profiles || {};
  const campaigns = analytics.campaigns || {};
  const engagement = campaigns.engagement || {};
  const issues = analytics.issues || {};
  const funnel = analytics.funnel || {};
  const recipients = campaigns.recipients || {};

  const cards = $('nl-analytics-cards');
  cards.replaceChildren(
    analyticsCard('New subscribers · 30 days', String(audience.new_last_30_days ?? 0), `${audience.unsubscribed_last_30_days ?? 0} unsubscribed · net ${audience.net_subscriber_growth_30d ?? 0}`),
    analyticsCard('Campaign delivery rate', formatPct(campaigns.delivery_rate_pct), `${recipients.sent ?? 0} sent · ${recipients.failed ?? 0} failed`),
    analyticsCard('Inbox delivery rate', formatPct(engagement.inbox_delivery_rate_pct), `${engagement.delivered ?? 0} delivered via webhooks`),
    analyticsCard('Open rate', formatPct(engagement.open_rate_pct), `${engagement.unique_opens ?? 0} unique opens · ${engagement.total_opens ?? 0} total`),
    analyticsCard('Click rate (CTR)', formatPct(engagement.click_rate_pct), `${engagement.unique_clicks ?? 0} unique clicks · ${engagement.total_clicks ?? 0} total`),
    analyticsCard('Click-to-open rate', formatPct(engagement.click_to_open_rate_pct), 'Unique clicks ÷ unique opens'),
    analyticsCard('Bounce rate', formatPct(engagement.bounce_rate_pct), `${engagement.bounces ?? 0} bounces · ${formatPct(engagement.complaint_rate_pct)} complaints`),
    analyticsCard('Guest profiles enrolled', String(guests.enrolled_active ?? 0), `${guests.unique_valid_emails ?? 0} unique valid guest emails`),
    analyticsCard('Unsubscribed', String(audience.unsubscribed_subscribers ?? 0), `${formatPct(audience.unsubscribe_rate_pct)} of known list · ${audience.suppressed_total ?? 0} suppressed`),
  );

  const activeBySource = audience.active_by_source || {};
  const totalActive = Math.max(1, Number(audience.active_subscribers || 0));
  const sourceRows = Object.entries(activeBySource).map(([source, count]) => [
    sourceLabel(source), count, formatPct(Math.round((Number(count) / totalActive) * 1000) / 10),
  ]);
  $('nl-source-table').replaceChildren(table(['Source', 'Active subscribers', 'Share'], sourceRows, 'No active subscribers yet.'));

  $('nl-guest-coverage').replaceChildren(table(
    ['Metric', 'Count'],
    [
      ['Active guest profiles', guests.total_active ?? 0],
      ['Rows with valid email', guests.with_valid_email_rows ?? 0],
      ['Unique valid emails', guests.unique_valid_emails ?? 0],
      ['Enrolled and active', guests.enrolled_active ?? 0],
      ['Suppressed or unsubscribed', guests.suppressed_or_unsubscribed ?? 0],
      ['Invalid or missing email', guests.invalid_or_missing_email ?? 0],
      ['Not yet synced', guests.not_synced ?? 0],
    ],
    'No guest profiles found.',
  ));
  $('nl-guest-summary').textContent = `${guests.enrolled_active ?? 0} of ${guests.unique_valid_emails ?? 0} unique valid guest emails enrolled · ${guests.suppressed_or_unsubscribed ?? 0} suppressed/unsubscribed · ${guests.not_synced ?? 0} not yet synced.`;
  $('nl-guest-note').textContent = `${guests.enrolled_active ?? 0} of ${guests.unique_valid_emails ?? 0} guest emails enrolled`;

  const campaignSummary = [
    `${campaigns.total ?? 0} total campaigns`,
    `${campaigns.completed ?? 0} completed`,
    `${issues.total ?? 0} autonomous issues`,
    `${recipients.sent ?? 0} emails sent`,
    `${recipients.failed ?? 0} failed`,
    `${recipients.skipped_suppressed ?? 0} skipped as suppressed`,
    `${recipients.pending ?? 0} pending`,
    `failure rate ${formatPct(campaigns.failure_rate_pct)}`,
    `${engagement.delivered ?? 0} delivered`,
    `open rate ${formatPct(engagement.open_rate_pct)}`,
    `CTR ${formatPct(engagement.click_rate_pct)}`,
    `CTOR ${formatPct(engagement.click_to_open_rate_pct)}`,
    `bounce rate ${formatPct(engagement.bounce_rate_pct)}`,
    `complaint rate ${formatPct(engagement.complaint_rate_pct)}`,
  ];
  $('nl-campaign-summary').textContent = campaignSummary.join(' · ');
  const recentRows = (campaigns.recent || []).map((campaign) => [
    campaign.name || campaign.subject,
    campaign.theme_slug ? `Theme · ${campaign.theme_slug}` : campaign.kind === 'autonomous' ? `Autonomous · ${campaign.issue_key || 'issue'}` : 'Manual',
    String(campaign.status || '').replaceAll('_', ' '),
    campaign.total_recipients ?? 0,
    campaign.sent_count ?? 0,
    campaign.failed_count ?? 0,
    campaign.skipped_count ?? 0,
    formatPct(campaign.delivery_rate_pct),
    campaign.delivered ?? 0,
    campaign.unique_opens ?? 0,
    campaign.unique_clicks ?? 0,
    formatPct(campaign.open_rate_pct),
    formatPct(campaign.click_rate_pct),
    formatPct(campaign.click_to_open_rate_pct),
    formatPct(campaign.bounce_rate_pct),
    shortDate(campaign.updated_at || campaign.created_at),
  ]);
  $('nl-campaign-analytics').replaceChildren(table(
    ['Campaign', 'Type', 'Status', 'Recipients', 'Sent', 'Failed', 'Skipped', 'Delivery', 'Delivered', 'Opens', 'Clicks', 'Open rate', 'CTR', 'CTOR', 'Bounce rate', 'Updated'],
    recentRows,
    'No campaigns yet. The first autonomous issue will appear here when sent.',
  ));

  const themeRows = (campaigns.by_theme || []).map((theme) => [
    theme.theme_slug,
    theme.campaigns,
    theme.sent,
    theme.delivered,
    formatPct(theme.open_rate_pct),
    formatPct(theme.click_rate_pct),
    formatPct(theme.click_to_open_rate_pct),
    formatPct(theme.bounce_rate_pct),
    formatPct(theme.complaint_rate_pct),
  ]);
  $('nl-theme-analytics').replaceChildren(table(
    ['Theme', 'Campaigns', 'Sent', 'Delivered', 'Open rate', 'CTR', 'CTOR', 'Bounce rate', 'Complaint rate'],
    themeRows,
    'No themed newsletter campaigns yet.',
  ));

  const learning = analytics.learning || {};
  const linkRows = (learning.top_links || []).map((link) => [
    link.url, link.clicks, link.unique_clickers,
  ]);
  $('nl-top-links').replaceChildren(table(
    ['Link', 'Total clicks', 'Unique clickers'], linkRows, 'No newsletter link clicks yet.',
  ));
  const learningRows = (learning.episode_signals || []).map((signal) => [
    signal.episode_id,
    signal.unique_clicks,
    signal.total_clicks,
    signal.impressions,
    formatPct(signal.click_through_rate_pct),
    formatPct(signal.selection_boost_pct),
  ]);
  $('nl-learning-table').replaceChildren(table(
    ['Episode ID', 'Unique clicks', 'Total clicks', 'Impressions', 'CTR', 'Selection boost'],
    learningRows,
    'No episode click signals yet. Signals appear after newsletter clicks are recorded.',
  ));
  $('nl-learning-summary').textContent = `${learning.guardrail_note || ''} Signals are also synced into Growth Intelligence for reporting and experiments.`.trim();

  const events = funnel.events || {};
  const eventOrder = ['click', 'landing_view', 'subscribe_click', 'email_signup', 'listen_click', 'follow_click'];
  const eventLabels = {
    click: 'Social / amplification clicks',
    landing_view: 'Landing page views',
    subscribe_click: 'Subscribe button clicks',
    email_signup: 'Email signups',
    listen_click: 'Listen clicks',
    follow_click: 'Follow clicks',
  };
  const funnelRows = eventOrder.map((key) => [
    eventLabels[key] || key,
    Number((events[key] || {}).unique_valid || 0),
    Number((events[key] || {}).raw || 0),
  ]);
  $('nl-funnel-table').replaceChildren(table(['Stage', 'Unique valid', 'Raw events'], funnelRows, 'No funnel events recorded yet.'));
  const rates = funnel.conversion_rates_pct || {};
  $('nl-funnel-summary').textContent = [
    `Click → landing view ${formatPct(rates.click_to_landing_view)}`,
    `Landing → email signup ${formatPct(rates.landing_to_email_signup)}`,
    `Landing → listen click ${formatPct(rates.landing_to_listen_click)}`,
    `Landing → follow click ${formatPct(rates.landing_to_follow_click)}`,
  ].join(' · ');
  const tracking = analytics.tracking || {};
  const webhookStatus = tracking.resend_webhook_configured
    ? 'Resend webhook: configured.'
    : 'Resend webhook: not configured yet.';
  const sendStatus = tracking.resend_broadcasts_configured
    ? `Newsletter send mode: ${tracking.newsletter_send_mode || 'auto'} (Resend Broadcasts configured; requires a key with Contacts/Segments/Broadcasts access).`
    : 'Resend Broadcasts: not configured; transactional email is the active fallback.';
  $('nl-analytics-note').textContent = `${analytics.notes || ''} ${webhookStatus} ${sendStatus} Updated ${shortDate(analytics.generated_at)}.`.trim();
}

function renderDashboard(data) {
  renderSummary(data.summary || {});
  renderAnalytics(data.analytics || {});
  const subscribers = (data.subscribers || []).map((item) => [
    item.email, item.name, item.source, item.status, item.suppression_reason, shortDate(item.updated_at),
  ]);
  const subscribersWrap = $('nl-subscribers');
  subscribersWrap.replaceChildren(table(
    ['Email', 'Name', 'Source', 'Status', 'Suppression', 'Updated'],
    subscribers,
    'No subscribers imported yet.',
  ));
  const suppressions = (data.suppressions || []).map((item) => [
    item.email, item.reason, item.source, shortDate(item.updated_at),
  ]);
  $('nl-suppressions').replaceChildren(table(
    ['Email', 'Reason', 'Source', 'Updated'], suppressions, 'No suppressed addresses yet.',
  ));
  const imports = (data.imports || []).map((item) => [
    shortDate(item.created_at), item.filename || item.list_kind,
    `${item.total_rows} rows`,
    `${item.summary.subscribed_added ?? 0} added · ${item.summary.subscribed_updated ?? 0} updated · ${item.summary.suppressed_added ?? 0} suppressed · ${item.summary.skipped_suppressed ?? 0} skipped`,
  ]);
  $('nl-imports').replaceChildren(table(
    ['Imported', 'File', 'Rows', 'Result'], imports, 'No imports yet.',
  ));
  renderCampaigns(data.campaigns || []);
  renderAutomation(data.automation || {});
  renderSeasonal(data.seasonal || {});
  renderIssues(data.issues || []);
}

function renderSeasonal(seasonal) {
  const note = $('nl-seasonal-note');
  if (!note) return;
  const parts = [];
  const current = seasonal.current;
  if (current) {
    parts.push(`Current seasonal theme: ${current.label} (${calendarDate(current.window_start)} – ${calendarDate(current.window_end)}), applied automatically to the matching issue.`);
  } else {
    parts.push('No seasonal theme is active today.');
  }
  const upcoming = seasonal.upcoming || [];
  if (upcoming.length) {
    const next = upcoming[0];
    const when = next.days_until === 0
      ? 'starts today'
      : `in ${next.days_until} day${next.days_until === 1 ? '' : 's'}`;
    parts.push(`Next: ${next.label} (${calendarDate(next.window_start)} – ${calendarDate(next.window_end)}, ${when}).`);
  }
  parts.push('Themed months style the monthly issue and the first weekly issue in the observance window; Christmas and New Year theme every issue in their windows.');
  note.textContent = parts.join(' ');
}

function renderAutomation(settings) {
  $('nl-weekly-enabled').checked = Boolean(settings.weekly_enabled);
  $('nl-monthly-enabled').checked = Boolean(settings.monthly_enabled);
  $('nl-weekly-weekday').value = String(settings.weekly_weekday ?? 1);
  $('nl-weekly-hour').value = String(settings.weekly_hour_utc ?? 14);
  $('nl-monthly-weekday').value = String(settings.monthly_weekday ?? 1);
  $('nl-monthly-hour').value = String(settings.monthly_hour_utc ?? 14);
  const nextWeekly = settings.next_weekly_at ? shortDate(settings.next_weekly_at) : 'Not scheduled';
  const nextMonthly = settings.next_monthly_at ? shortDate(settings.next_monthly_at) : 'Not scheduled';
  const catchUp = settings.catch_up_hours ? ` · Catch-up window: ${settings.catch_up_hours}h` : '';
  $('nl-autopilot-next').textContent = `${settings.summary || 'Weekly/monthly schedule'} · Next weekly: ${nextWeekly} · Next monthly: ${nextMonthly}${catchUp}`;
}

function renderIssues(issues) {
  const container = $('nl-issues');
  container.replaceChildren();
  if (!issues.length) {
    const p = document.createElement('p');
    p.className = 'field-hint';
    p.textContent = 'No autonomous issues generated yet.';
    container.appendChild(p);
    return;
  }
  issues.forEach((issue) => {
    const card = document.createElement('article');
    card.className = 'newsletter-campaign';
    const head = document.createElement('div');
    head.className = 'newsletter-campaign-head';
    const wrap = document.createElement('div');
    const title = document.createElement('h4');
    title.textContent = `${issue.issue_type === 'monthly' ? 'Monthly' : 'Weekly'} · ${issue.subject}`;
    const meta = document.createElement('div');
    meta.className = 'field-hint';
    meta.textContent = `${issue.issue_key} · generated ${shortDate(issue.generated_at)}${issue.sent_at ? ` · sent ${shortDate(issue.sent_at)}` : ''}`;
    wrap.append(title, meta);
    const chip = document.createElement('span');
    chip.className = 'newsletter-chip';
    chip.textContent = String(issue.status || '').replaceAll('_', ' ');
    head.append(wrap, chip);
    card.appendChild(head);
    const counts = document.createElement('p');
    counts.className = 'field-hint';
    counts.textContent = `Recipients ${issue.total_recipients || 0} · sent ${issue.sent_count || 0} · failed ${issue.failed_count || 0} · skipped ${issue.skipped_count || 0}`;
    card.appendChild(counts);
    container.appendChild(card);
  });
}

function renderCampaigns(campaigns) {
  const container = $('nl-campaigns');
  container.replaceChildren();
  if (!campaigns.length) {
    const p = document.createElement('p');
    p.className = 'field-hint';
    p.textContent = 'No newsletter campaigns yet. Save a draft above.';
    container.appendChild(p);
    return;
  }
  campaigns.forEach((campaign) => {
    const card = document.createElement('article');
    card.className = 'newsletter-campaign';
    const head = document.createElement('div');
    head.className = 'newsletter-campaign-head';
    const titleWrap = document.createElement('div');
    const title = document.createElement('h4');
    title.textContent = campaign.subject;
    const meta = document.createElement('div');
    meta.className = 'field-hint';
    meta.textContent = `${campaign.name || `Campaign #${campaign.id}`} · created ${shortDate(campaign.created_at)}`;
    titleWrap.append(title, meta);
    const chip = document.createElement('span');
    chip.className = 'newsletter-chip';
    chip.textContent = campaign.status.replaceAll('_', ' ');
    head.append(titleWrap, chip);
    card.appendChild(head);

    const counts = document.createElement('p');
    counts.className = 'field-hint';
    const scheduled = campaign.scheduled_at ? ` · scheduled ${shortDate(campaign.scheduled_at)}` : '';
    counts.textContent = `Recipients: ${campaign.total_recipients || 0} · sent ${campaign.sent_count || 0} · failed ${campaign.failed_count || 0} · skipped ${campaign.skipped_count || 0}${scheduled}${campaign.last_error ? ` · ${campaign.last_error}` : ''}`;
    card.appendChild(counts);

    const actions = document.createElement('div');
    actions.className = 'newsletter-campaign-actions';
    const previewBtn = document.createElement('button');
    previewBtn.type = 'button';
    previewBtn.className = 'secondary-button';
    previewBtn.textContent = 'Preview';
    previewBtn.addEventListener('click', () => previewCampaign(campaign.id));
    actions.appendChild(previewBtn);

    if (campaign.status === 'draft') {
      const approveBtn = document.createElement('button');
      approveBtn.type = 'button';
      approveBtn.className = 'primary-button';
      approveBtn.textContent = 'Approve';
      approveBtn.addEventListener('click', async () => {
        if (!window.confirm('Approve this newsletter content for sending? No email is sent yet.')) return;
        try {
          setMessage('Approving campaign…');
          await api(`/api/newsletter/campaigns/${campaign.id}/approve`, { method: 'POST', body: {} });
          setMessage('Campaign approved. Review the recipient count before sending.');
          await refresh();
        } catch (error) { setMessage(error.message, true); }
      });
      actions.appendChild(approveBtn);
      const cancelBtn = document.createElement('button');
      cancelBtn.type = 'button';
      cancelBtn.className = 'ghost-button';
      cancelBtn.textContent = 'Cancel';
      cancelBtn.addEventListener('click', async () => {
        if (!window.confirm('Cancel this draft campaign?')) return;
        try {
          await api(`/api/newsletter/campaigns/${campaign.id}/cancel`, { method: 'POST', body: {} });
          setMessage('Campaign cancelled.');
          await refresh();
        } catch (error) { setMessage(error.message, true); }
      });
      actions.appendChild(cancelBtn);
    }

    if (campaign.status === 'approved' || campaign.status === 'sending') {
      const sendBtn = document.createElement('button');
      sendBtn.type = 'button';
      sendBtn.className = 'primary-button';
      sendBtn.textContent = 'Send next batch';
      sendBtn.addEventListener('click', async () => {
        const okay = window.confirm('Send the next batch of real newsletter emails? Unsubscribed and suppressed addresses are excluded.');
        if (!okay) return;
        try {
          setMessage('Sending newsletter batch…');
          const result = await api(`/api/newsletter/campaigns/${campaign.id}/send`, {
            method: 'POST',
            body: { confirm: true, batch_limit: 25 },
          });
          const batch = result.batch || {};
          setMessage(`Batch complete: ${batch.sent || 0} sent, ${batch.failed || 0} failed, ${batch.skipped_suppressed || 0} skipped. Status: ${result.status}.`, (batch.failed || 0) > 0);
          await refresh();
        } catch (error) { setMessage(error.message, true); }
      });
      actions.appendChild(sendBtn);
      const cancelBtn = document.createElement('button');
      cancelBtn.type = 'button';
      cancelBtn.className = 'ghost-button';
      cancelBtn.textContent = 'Cancel';
      cancelBtn.addEventListener('click', async () => {
        if (!window.confirm('Cancel this approved campaign before sending?')) return;
        try {
          await api(`/api/newsletter/campaigns/${campaign.id}/cancel`, { method: 'POST', body: {} });
          setMessage('Campaign cancelled.');
          await refresh();
        } catch (error) { setMessage(error.message, true); }
      });
      actions.appendChild(cancelBtn);
    }

    if (campaign.status === 'completed_with_failures' && (campaign.failed_count || 0) > 0) {
      const retryBtn = document.createElement('button');
      retryBtn.type = 'button';
      retryBtn.className = 'primary-button';
      retryBtn.textContent = 'Retry failed recipients';
      retryBtn.addEventListener('click', async () => {
        const okay = window.confirm(
          `Retry the ${campaign.failed_count} failed recipient(s) via Resend Broadcasts? Only failed recipients who are still subscribed and not suppressed will be included.`
        );
        if (!okay) return;
        try {
          setMessage('Preparing Broadcast retry for failed recipients…');
          const result = await api(`/api/newsletter/campaigns/${campaign.id}/retry-failed`, {
            method: 'POST',
            body: { confirm: true },
          });
          const counts = result.counts || {};
          setMessage(
            `Retry complete: ${result.broadcast_id ? 'Broadcast sent' : 'no eligible recipients'} · sent ${counts.sent || 0} · failed ${counts.failed || 0} · skipped ${counts.skipped_suppressed || 0}. Status: ${result.status}.`,
            (counts.failed || 0) > 0
          );
          await refresh();
        } catch (error) { setMessage(error.message, true); }
      });
      actions.appendChild(retryBtn);
    }
    card.appendChild(actions);
    container.appendChild(card);
  });
}

async function previewCampaign(id) {
  try {
    const data = await api(`/api/newsletter/campaigns/${id}/preview`);
    $('nl-preview-meta').textContent = `${data.campaign.subject} · ${data.recipient_count} eligible recipient(s) · unsubscribe footer included`;
    $('nl-preview-body').textContent = data.preview_text;
    $('nl-preview').hidden = false;
    $('nl-preview').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (error) { setMessage(error.message, true); }
}

async function refresh() {
  try {
    const data = await api('/api/newsletter/dashboard');
    renderDashboard(data);
  } catch (error) { setMessage(error.message, true); }
}

$('nl-import-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const file = $('nl-csv-file').files[0];
  if (!file) return;
  if (file.size > 5 * 1024 * 1024) {
    setMessage('The CSV is larger than 5 MB. Export a smaller list first.', true);
    return;
  }
  try {
    setMessage('Importing WordPress CSV…');
    const csvText = await file.text();
    const data = await api('/api/newsletter/import/wordpress', {
      method: 'POST', body: { csv_text: csvText, filename: file.name },
    });
    const r = data.result;
    setMessage(`Import complete: ${r.subscribed_added} added, ${r.subscribed_updated} updated, ${r.suppressed_added} newly suppressed, ${r.skipped_suppressed} already suppressed, ${r.skipped_invalid_email} invalid, ${r.skipped_unknown_status} unknown status.`);
    $('nl-import-form').reset();
    await refresh();
  } catch (error) { setMessage(error.message, true); }
});

$('nl-guest-sync-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const confirmed = window.confirm(
    'Add all active guest profiles with valid email addresses to the newsletter audience? They will receive future newsletter issues unless they unsubscribe. Every email includes a one-click unsubscribe link, and existing opt-outs are never overridden.'
  );
  if (!confirmed) return;
  try {
    setMessage('Adding guest profiles…');
    const data = await api('/api/newsletter/sync-guest-profiles', { method: 'POST', body: { confirm: true } });
    const r = data.result;
    setMessage(`Guest profiles: ${r.added} added, ${r.updated} updated, ${r.skipped_suppressed} already suppressed, ${r.skipped_unsubscribed} unsubscribed, ${r.skipped_duplicate} duplicate, ${r.invalid} invalid.`);
    await refresh();
  } catch (error) { setMessage(error.message, true); }
});

$('nl-suppress-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  try {
    await api('/api/newsletter/suppressions', {
      method: 'POST',
      body: { email: $('nl-suppress-email').value, reason: $('nl-suppress-reason').value },
    });
    setMessage('Email added to the permanent do-not-send list.');
    $('nl-suppress-email').value = '';
    await refresh();
  } catch (error) { setMessage(error.message, true); }
});

$('nl-campaign-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  try {
    await api('/api/newsletter/campaigns', {
      method: 'POST',
      body: {
        name: $('nl-campaign-name').value,
        subject: $('nl-campaign-subject').value,
        body_text: $('nl-campaign-body').value,
      },
    });
    $('nl-campaign-form').reset();
    setMessage('Campaign draft saved. Approve it when ready; no email was sent.');
    await refresh();
  } catch (error) { setMessage(error.message, true); }
});

$('nl-preview-close').addEventListener('click', () => { $('nl-preview').hidden = true; });
$('nl-refresh').addEventListener('click', async () => {
  setMessage('Refreshing newsletter analytics…');
  await refresh();
  setMessage('Newsletter analytics refreshed.');
});

$('nl-autopilot-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  try {
    const data = await api('/api/newsletter/automation/settings', {
      method: 'POST',
      body: {
        weekly_enabled: $('nl-weekly-enabled').checked,
        monthly_enabled: $('nl-monthly-enabled').checked,
        weekly_weekday: Number($('nl-weekly-weekday').value),
        weekly_hour_utc: Number($('nl-weekly-hour').value),
        monthly_weekday: Number($('nl-monthly-weekday').value),
        monthly_hour_utc: Number($('nl-monthly-hour').value),
      },
    });
    renderAutomation(data.automation || {});
    setMessage('Autopilot settings saved. Enabled schedules will send real email automatically.');
    await refresh();
  } catch (error) { setMessage(error.message, true); }
});

function openIssuePreview(type) {
  const dateInput = $('nl-preview-date');
  const previewDate = dateInput ? dateInput.value : '';
  const dateQuery = previewDate ? `&date=${encodeURIComponent(previewDate)}` : '';
  window.open(`/api/newsletter/automation/preview?type=${encodeURIComponent(type)}&format=html${dateQuery}`, '_blank', 'noopener');
}
$('nl-preview-weekly').addEventListener('click', () => openIssuePreview('weekly'));
$('nl-preview-monthly').addEventListener('click', () => openIssuePreview('monthly'));

const testEmailInput = $('nl-test-email');
if (testEmailInput) {
  try { testEmailInput.value = window.localStorage.getItem('mtNewsletterTestEmail') || ''; } catch (_) { /* ignore */ }
}
$('nl-sync-broadcasts').addEventListener('click', async () => {
  if (!window.confirm('Sync active subscribers to the Resend Broadcasts audience? Suppressed and unsubscribed contacts will be removed from the sending segment.')) return;
  const button = $('nl-sync-broadcasts');
  button.disabled = true;
  try {
    setMessage('Syncing Resend Broadcasts audience…');
    const data = await api('/api/newsletter/broadcasts/sync', { method: 'POST', body: {} });
    const r = data.result || {};
    setMessage(`Broadcasts audience synced: ${r.desired_subscribers ?? 0} active subscribers, ${r.created ?? 0} created, ${r.updated ?? 0} updated, ${r.added_to_segment ?? 0} added to segment, ${r.removed_from_segment ?? 0} removed, ${(r.remote_unsubscribed || []).length} remote unsubscribes suppressed.`);
    await refresh();
  } catch (error) { setMessage(error.message, true); }
  finally { button.disabled = false; }
});

$('nl-send-test').addEventListener('click', async () => {
  const toEmail = $('nl-test-email').value.trim();
  if (!toEmail) {
    setMessage('Enter an email address to receive the test issue.', true);
    $('nl-test-email').focus();
    return;
  }
  const button = $('nl-send-test');
  button.disabled = true;
  try {
    setMessage('Sending test email…');
    const data = await api('/api/newsletter/automation/test', {
      method: 'POST',
      body: { to_email: toEmail, issue_type: 'weekly' },
    });
    try { window.localStorage.setItem('mtNewsletterTestEmail', toEmail); } catch (_) { /* ignore */ }
    setMessage(`Test email sent to ${data.to_email} · ${data.subject}${data.provider_message_id ? ` · ${data.provider_message_id}` : ''}`);
  } catch (error) { setMessage(error.message, true); }
  finally { button.disabled = false; }
});

refresh();
