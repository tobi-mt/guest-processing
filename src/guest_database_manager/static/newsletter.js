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

function renderSummary(summary) {
  $('nl-active').textContent = String(summary.subscribers_active ?? 0);
  const sourceParts = Object.entries(summary.active_by_source || {}).map(([key, value]) => `${key}: ${value}`);
  $('nl-active-note').textContent = sourceParts.length ? sourceParts.join(' · ') : 'No active subscribers yet';
  $('nl-eligible').textContent = String(summary.eligible_recipients ?? 0);
  $('nl-suppressed').textContent = String(summary.suppressed_total ?? 0);
  $('nl-sender').textContent = summary.sender_configured ? 'Ready' : 'Not configured';
  $('nl-guest-note').textContent = `${summary.guests_opted_in ?? 0} guest opt-ins · ${summary.guests_without_marketing_opt_in ?? 0} without marketing consent excluded`;
  $('nl-guest-summary').textContent = `${summary.guests_opted_in ?? 0} guests explicitly opted in. Only those are eligible from the guest list.`;
}

function renderDashboard(data) {
  renderSummary(data.summary || {});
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
  renderIssues(data.issues || []);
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
  $('nl-autopilot-next').textContent = `${settings.summary || 'Weekly/monthly schedule'} · Next weekly: ${nextWeekly} · Next monthly: ${nextMonthly}`;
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
    counts.textContent = `Recipients: ${campaign.total_recipients || 0} · sent ${campaign.sent_count || 0} · failed ${campaign.failed_count || 0} · skipped ${campaign.skipped_count || 0}${campaign.last_error ? ` · ${campaign.last_error}` : ''}`;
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
  try {
    const data = await api('/api/newsletter/sync-guests', { method: 'POST', body: {} });
    const r = data.result;
    setMessage(`Guest opt-in sync: ${r.added} added, ${r.updated} updated, ${r.skipped_suppressed} already suppressed, ${r.skipped_unsubscribed} unsubscribed.`);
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
  window.open(`/api/newsletter/automation/preview?type=${encodeURIComponent(type)}&format=html`, '_blank', 'noopener');
}
$('nl-preview-weekly').addEventListener('click', () => openIssuePreview('weekly'));
$('nl-preview-monthly').addEventListener('click', () => openIssuePreview('monthly'));

refresh();
