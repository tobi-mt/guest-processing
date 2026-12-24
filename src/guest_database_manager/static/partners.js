(() => {
  const $ = (selector) => document.querySelector(selector);
  const csrf = () => (document.cookie.split(';').map((v) => v.trim()).find((v) => v.startsWith('dashboard_csrf=')) || '').split('=').slice(1).join('=');
  const escape = (value) => String(value ?? '').replace(/[&<>'"]/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[char]));
  const {stageFor, nextStepFor, matchesFilters, sortProspects} = window.PartnerWorkflow;
  const stageLabel = {contact:'Needs recipient', research:'Needs verification', sources:'Needs evidence', pitch:'Ready to pitch', follow_up:'Follow-up due', outreach:'Sent / Outreach', recommended:'Recommended'};
  const stageHelp = {
    contact:'Select the person this partnership should reach.',
    research:'Confirm the recipient’s current role with a public source.',
    sources:'Add a second independent source before drafting.',
    pitch:'Compare grounded pitch variants and approve the best one.',
    follow_up:'Sent with no reply yet — prepare one short follow-up for approval.',
    outreach:'Track delivery and record the outreach outcome here — no pitch editing needed.',
  };
  const FOLLOW_UP_PREVIEW_NOTE = 'The preview matches the outgoing layout exactly, without a tracking pixel or active links.';
  const REGION_LABELS = {africa:'Africa', asia:'Asia', europe:'Europe', latin_america:'Latin America', middle_east:'Middle East', north_america:'North America', oceania:'Oceania', global:'Global'};
  const regionText = (item) => REGION_LABELS[String(item?.region || '').toLowerCase()] || '';
  let activeStage = 'all';
  let latestProspects = [];
  let latestTemplates = [];
  let roleInboxMinFit = 75;
  let recommendedMinFit = 70;
  const PARTNER_TABS = ['overview', 'pipeline', 'sent', 'discover', 'insights'];
  const isOutreachStage = (stage) => stage === 'outreach' || stage === 'follow_up';
  let activeOutreachFilter = 'all';
  let activeTab = 'overview';
  const skippedNext = new Set();
  const activeDraftsOf = (item) => (item.drafts || []).filter((draft) => draft.status !== 'retired');
  const recipientPickerHtml = (item) => {
    const candidates = (item.contact_candidates || []).filter((candidate) => candidate && candidate.contact_email);
    if (!candidates.length) return '';
    const rows = candidates.map((candidate) => {
      const inbox = candidate.recipient_kind !== 'named_person';
      const blocked = inbox && Number(item.fit_score || 0) < roleInboxMinFit;
      const label = `${escape(candidate.contact_name || candidate.role_title || 'Team inbox')} <${escape(candidate.contact_email)}>${candidate.role_title ? ` · ${escape(candidate.role_title)}` : ''}${inbox ? ` · Team inbox fallback${blocked ? ` (needs fit ${roleInboxMinFit}+)` : ''}` : ' · Named recipient'}`;
      return `<div class="recipient-option"><input type="checkbox" id="recipient-option-${escape(candidate.id)}" data-recipient-option value="${escape(candidate.id)}" ${blocked ? 'disabled' : 'checked'}><label for="recipient-option-${escape(candidate.id)}">${label}</label><button class="secondary-button" type="button" data-draft-candidate="${escape(candidate.id)}" ${blocked ? 'disabled' : ''}>Draft for this recipient</button></div>`;
    }).join('');
    return `<section class="recipient-picker"><h4>Recipient options (${candidates.length})</h4><p class="field-hint">Each recipient gets separate personalised variants, approval and outbox delivery. Nothing sends until you approve that recipient’s draft.</p><div class="recipient-option-list">${rows}</div><button class="secondary-button" type="button" data-draft-all-recipients="${escape(item.id)}">Generate individual drafts for selected recipients</button></section>`;
  };
  const recipientKindLabel = (kind) => ({named_person: 'Named recipient', role_inbox: 'Team inbox'}[kind] || 'Needs recipient');
  const recipientBadge = (item) => {
    const rec = item.recommendation || {};
    const kind = rec.recipient_kind || item.recipient_kind || (item.contact_name ? 'named_person' : 'none');
    if (rec.has_recipient) {
      return `<span class="partner-badge ${kind === 'named_person' ? 'is-named' : 'is-role'}">${escape(kind === 'named_person' ? 'Named recipient' : 'Team inbox fallback')}</span>`;
    }
    return '<span class="partner-badge is-missing">Needs recipient</span>';
  };
  const tierBadge = (item) => item.tier === 'flagship'
    ? '<span class="partner-badge is-flagship">Flagship reach</span>'
    : '';
  const recommendationReasons = (item) => {
    const reasons = (item.recommendation || {}).reasons || [];
    return reasons.length ? `<ul class="partner-reason-list">${reasons.map((reason) => `<li>${escape(reason)}</li>`).join('')}</ul>` : '';
  };
  let workflowStatusTimer = null;
  function setWorkflowStatus(message, state = 'busy') {
    const target = $('#partner-workflow-status');
    const label = $('#partner-workflow-status-text');
    if (!target || !label) return;
    if (workflowStatusTimer) clearTimeout(workflowStatusTimer);
    label.textContent = message || '';
    target.dataset.state = state;
    target.hidden = !message;
    target.setAttribute('aria-busy', String(state === 'busy'));
    if (state !== 'busy' && message) {
      workflowStatusTimer = setTimeout(() => {
        if (target.dataset.state === state) target.hidden = true;
      }, state === 'error' ? 12000 : 6000);
    }
  }
  function setButtonBusy(button, busy, busyLabel = '') {
    if (!button) return;
    if (busy) {
      if (!button.dataset.originalLabel) button.dataset.originalLabel = button.textContent.trim();
      button.disabled = true;
      button.classList.add('is-busy');
      button.setAttribute('aria-busy', 'true');
      if (busyLabel) button.textContent = busyLabel;
    } else {
      button.disabled = false;
      button.classList.remove('is-busy');
      button.removeAttribute('aria-busy');
      if (button.dataset.originalLabel) {
        button.textContent = button.dataset.originalLabel;
        delete button.dataset.originalLabel;
      }
    }
  }
  function setCardBusy(card, busy) {
    card?.classList.toggle('is-working', Boolean(busy));
    if (card) card.setAttribute('aria-busy', String(Boolean(busy)));
  }
  const nextStepMessages = {
    'select-best-contact': {button: 'Selecting recipient…', status: 'Saving the best recipient candidate and refreshing the fit score…', success: 'Recipient selected and fit refreshed.'},
    automate: {button: 'Researching…', status: 'Finding public sources and recipient candidates… this can take a few seconds.', success: 'Research complete — sources, candidates, and fit refreshed.'},
    'research-contact': {button: 'Verifying recipient…', status: 'Researching the recipient’s public profile from public sources…', success: 'Recipient research saved.'},
    draft: {button: 'Generating variants…', status: 'Generating three pitch variants from the verified evidence…', success: 'Three pitch variants are ready — compare and select one.', focusSelector: '.pitch-variant'},
    'follow-up': {button: 'Drafting follow-up…', status: 'Drafting a short follow-up from the sent pitch…', success: 'Follow-up ready — compare the rendered email, then approve when it feels right.', focusSelector: '.partner-follow-up'},
  };
  function clickActionFor(button) {
    if (button.dataset.draftCandidate) {
      const card = button.closest('.partner-card');
      const form = card?.querySelector('[data-pitch-generate-form]');
      return {
        url: `/api/partners/${card?.dataset.prospectId}/draft`,
        body: JSON.stringify({
          candidate_id: Number(button.dataset.draftCandidate),
          template_id: form?.querySelector('[name="template_id"]')?.value || '',
          tone: form?.querySelector('[name="tone"]')?.value || 'warm',
        }),
        busy: 'Generating…', status: 'Generating personalised pitch variants for this recipient…',
        success: 'Personalised variants created for this recipient — select and approve when ready.',
        focusSelector: '.recipient-draft-group',
      };
    }
    if (button.dataset.draftAllRecipients) {
      const card = button.closest('.partner-card');
      const selected = [...(card?.querySelectorAll('[data-recipient-option]:checked') || [])].map((input) => Number(input.value));
      if (!selected.length) return {error: 'Select at least one recipient option first.'};
      const form = card?.querySelector('[data-pitch-generate-form]');
      return {
        url: `/api/partners/${button.dataset.draftAllRecipients}/draft-recipients`,
        body: JSON.stringify({
          candidate_ids: selected,
          template_id: form?.querySelector('[name="template_id"]')?.value || '',
          tone: form?.querySelector('[name="tone"]')?.value || 'warm',
        }),
        busy: 'Generating…', status: `Generating individual personalised variants for ${selected.length} recipient(s)…`,
        success: `${selected.length} recipient draft set(s) ready — review and approve each recipient individually.`,
        focusSelector: '.recipient-draft-group',
      };
    }
    if (button.dataset.review) return {url: `/api/partner-pitches/${button.dataset.review}/review`, body: JSON.stringify({decision: button.dataset.decision}), busy: 'Saving…', status: 'Saving the review decision…', success: 'Review decision saved.'};
    if (button.dataset.followUp) return {url: `/api/partner-pitches/${button.dataset.followUp}/follow-up`, body: '{}', busy: 'Drafting…', status: 'Drafting a short follow-up from the sent pitch…', success: 'Follow-up draft ready for review.', focusSelector: '.partner-follow-up'};
    if (button.dataset.researchContact) return {url: `/api/partners/${button.dataset.researchContact}/research-contact`, body: '{}', busy: 'Verifying…', status: 'Researching the recipient’s public profile…', success: 'Recipient research saved.'};
    if (button.dataset.automate) return {url: `/api/partners/${button.dataset.automate}/automate`, body: '{}', busy: 'Researching…', status: 'Enriching public sources and finding recipients… this can take a few seconds.', success: 'Research complete — sources and candidates refreshed.'};
    if (button.dataset.analyze) return {url: `/api/partners/${button.dataset.analyze}/analyze`, body: '{}', busy: 'Refreshing fit…', status: 'Refreshing the fit score and strategy from current evidence…', success: 'Fit score refreshed.'};
    if (button.dataset.selectContact) return {url: `/api/partners/${button.dataset.selectContact}/select-contact`, body: JSON.stringify({candidate_id: Number(button.dataset.candidate)}), busy: 'Choosing…', status: 'Saving this recipient and refreshing the fit score…', success: 'Recipient saved and fit refreshed.'};
    if (button.dataset.selectBestContact) return {url: `/api/partners/${button.dataset.selectBestContact}/select-best-contact`, body: '{}', busy: 'Choosing…', status: 'Saving the best recipient candidate and refreshing the fit score…', success: 'Recipient saved and fit refreshed.'};
    if (button.dataset.selectDraft) return {url: `/api/partner-pitches/${button.dataset.selectDraft}/select`, body: '{}', busy: 'Selecting…', status: 'Selecting this variant and preparing the final send preview…', success: 'Variant selected — the final send preview is ready below.', focusSelector: '.final-pitch-preview'};
    if (button.dataset.approveHandoff) return {url: `/api/partner-pitches/${button.dataset.approveHandoff}/approve-handoff`, body: '{}', busy: 'Approving…', status: 'Approving this pitch and queueing the email in the outbox…', success: 'Email approved and queued — moved to Sent / Outreach.', focusSelector: '.partner-outreach-state', stageAfter: 'outreach'};
    if (button.dataset.handoff) return {url: `/api/partner-pitches/${button.dataset.handoff}/handoff`, body: '{}', busy: 'Queueing…', status: 'Queueing the approved email in the outbox…', success: 'Approved email queued — moved to Sent / Outreach.', focusSelector: '.partner-outreach-state', stageAfter: 'outreach'};
    if (button.dataset.outcome) {
      const select = document.querySelector(`[data-outcome-select="${button.dataset.outcome}"]`);
      return {url: `/api/partners/${button.dataset.outcome}/outcomes`, body: JSON.stringify({outcome: select?.value || 'contacted', pitch_draft_id: Number(button.dataset.pitch)}), busy: 'Saving…', status: 'Saving the outreach outcome…', success: 'Outreach outcome saved.', focusSelector: '.partner-outreach-state'};
    }
    return null;
  }
  function formActionFor(form) {
    if (form.dataset.qualityReviewForm) return {url: `/api/partner-pitches/${form.dataset.qualityReviewForm}/quality-review`, busy: 'Saving review…', status: 'Saving the quality review scores…', success: 'Quality review saved.'};
    if (form.dataset.draftEditForm) return {url: `/api/partner-pitches/${form.dataset.draftEditForm}/edit`, busy: 'Saving edits…', status: 'Saving your draft edits…', success: 'Draft edits saved.'};
    if (form.dataset.pitchGenerateForm) return {url: `/api/partners/${form.dataset.pitchGenerateForm}/draft`, busy: 'Generating variants…', status: 'Generating three pitch variants from the verified evidence…', success: 'Three pitch variants are ready — compare and select one.', focusSelector: '.pitch-variant'};
    const id = form.dataset.contactForm || form.dataset.contactResearchForm || form.dataset.evidenceForm;
    if (!id) return null;
    if (form.dataset.contactForm) return {url: `/api/partners/${id}/contact`, busy: 'Saving recipient…', status: 'Saving the recipient and refreshing the fit score…', success: 'Recipient saved and fit refreshed.'};
    if (form.dataset.contactResearchForm) return {url: `/api/partners/${id}/contact-research`, busy: 'Saving research…', status: 'Saving recipient research and refreshing the fit score…', success: 'Recipient research saved.'};
    return {url: `/api/partners/${id}/evidence`, busy: 'Adding source…', status: 'Adding the independent source and refreshing the fit score…', success: 'Independent source saved and fit refreshed.'};
  }
  function renderEmailPreviewNode(draftId, {label = 'Rendered email preview'} = {}) {
    if (!draftId) return '';
    return `<div class="partner-email-preview-wrap"><p class="partner-email-preview-label">${escape(label)} <span>Links are inactive in preview</span></p><div class="partner-email-preview" data-email-preview="${escape(draftId)}" role="document" aria-label="${escape(label)}">Loading rendered email…</div></div>`;
  }
  async function hydrateEmailPreviews() {
    const hosts = [...document.querySelectorAll('[data-email-preview]')];
    await Promise.all(hosts.map(async (host) => {
      const draftId = host.dataset.emailPreview;
      if (!draftId || host.dataset.loaded === 'true' || host.dataset.loading === 'true') return;
      host.dataset.loading = 'true';
      try {
        const response = await fetch(`/api/partner-pitches/${encodeURIComponent(draftId)}/preview`, {headers: {'Accept': 'application/json'}});
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error || 'Preview unavailable');
        const doc = new DOMParser().parseFromString(String(payload.html || ''), 'text/html');
        const shadow = host.shadowRoot || host.attachShadow({mode: 'open'});
        shadow.innerHTML = '';
        const style = document.createElement('style');
        style.textContent = 'a{color:#1a5fb4;text-decoration:underline}';
        const article = document.createElement('div');
        article.className = 'partner-email-preview-body';
        article.innerHTML = doc.body ? doc.body.innerHTML : '';
        article.addEventListener('click', (event) => {
          if (event.target.closest('a')) event.preventDefault();
        });
        shadow.append(style, article);
        host.dataset.loaded = 'true';
        host.removeAttribute('aria-busy');
      } catch (error) {
        host.textContent = `Preview unavailable: ${error.message}`;
      } finally {
        delete host.dataset.loading;
      }
    }));
  }
  function setActiveStage(stage) {
    activeStage = ['all', 'recommended', 'contact', 'research', 'sources', 'pitch'].includes(stage) ? stage : 'all';
    document.querySelectorAll('[data-stage-filter]').forEach((button) => {
      const active = button.dataset.stageFilter === activeStage;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });
  }
  function setOutreachFilter(filter) {
    activeOutreachFilter = ['all', 'follow_up'].includes(filter) ? filter : 'all';
    document.querySelectorAll('[data-outreach-filter]').forEach((button) => {
      const active = button.dataset.outreachFilter === activeOutreachFilter;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });
  }
  function activateTab(tab, {scroll = false, updateHash = true} = {}) {
    if (!PARTNER_TABS.includes(tab)) tab = 'overview';
    activeTab = tab;
    document.querySelectorAll('[data-partner-tab]').forEach((button) => {
      const active = button.dataset.partnerTab === tab;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-selected', String(active));
      button.tabIndex = active ? 0 : -1;
    });
    document.querySelectorAll('[data-partner-panel]').forEach((panel) => {
      panel.hidden = panel.dataset.partnerPanel !== tab;
    });
    if (updateHash) {
      try {
        history.replaceState(null, '', tab === 'overview' ? location.pathname + location.search : `#${tab}`);
      } catch (error) { /* history may be unavailable in embedded views */ }
    }
    if (scroll) {
      const panel = document.querySelector(`[data-partner-panel="${tab}"]`);
      const tabs = $('#partner-workspace-tabs');
      const compactBar = !tabs || window.matchMedia('(max-width: 900px)').matches;
      const stickyOffset = compactBar ? 12 : tabs.getBoundingClientRect().height + 86;
      const top = panel ? panel.getBoundingClientRect().top + window.scrollY - stickyOffset : 0;
      window.scrollTo({top: Math.max(0, top), behavior: 'auto'});
    }
  }
  function activePartnerFilters() {
    return {
      query: $('#partner-search')?.value.trim() || '',
      stage: activeStage,
      partner_type: $('#partner-type-filter')?.value || '',
      recipient: $('#partner-recipient-filter')?.value || '',
      region: $('#partner-region-filter')?.value || '',
      sort: $('#partner-sort')?.value || 'fit',
    };
  }
  function activeOutreachFilters() {
    return {
      query: $('#outreach-search')?.value.trim().toLowerCase() || '',
      filter: activeOutreachFilter,
      sort: $('#outreach-sort')?.value || 'follow_up',
    };
  }
  function populatePartnerTypeFilter(options) {
    const select = $('#partner-type-filter');
    if (!select) return;
    const current = select.value;
    const values = (options && options.length ? options : [])
      .map((item) => ({value: item.value, label: `${item.label || item.value} (${item.count ?? 0})`}));
    select.innerHTML = '<option value="">All partner types</option>' + values.map((item) => `<option value="${escape(item.value)}">${escape(item.label)}</option>`).join('');
    select.value = values.some((item) => item.value === current) ? current : '';
  }
  function populatePartnerRegionFilter(options) {
    const select = $('#partner-region-filter');
    if (!select) return;
    const current = select.value;
    const values = (options && options.length ? options : [])
      .map((item) => ({value: item.value, label: `${item.label || REGION_LABELS[item.value] || item.value} (${item.count ?? 0})`}));
    select.innerHTML = '<option value="">All regions</option>' + values.map((item) => `<option value="${escape(item.value)}">${escape(item.label)}</option>`).join('');
    select.value = values.some((item) => item.value === current) ? current : '';
  }
  function filterActiveProspects({revealStage = false} = {}) {
    const filters = activePartnerFilters();
    const activeItems = latestProspects.filter((item) => !isOutreachStage(stageFor(item)));
    const container = $('#prospects');
    if (!container) return;
    const cards = [...container.querySelectorAll('.partner-card')];
    const cardsById = new Map(cards.map((card) => [String(card.dataset.prospectId), card]));
    const sorted = sortProspects(activeItems, filters.sort);
    sorted.forEach((item) => {
      const card = cardsById.get(String(item.id));
      if (card) container.appendChild(card);
    });
    let visible = 0;
    sorted.forEach((item) => {
      const card = cardsById.get(String(item.id));
      if (!card) return;
      const show = matchesFilters(item, filters.query, filters.stage, filters);
      card.hidden = !show;
      if (show) visible += 1;
      if (revealStage && show && filters.stage !== 'all') {
        const workflow = card.querySelector('.partner-workflow');
        if (workflow) workflow.open = true;
      }
    });
    const activeLabels = [];
    if (filters.query) activeLabels.push(`search “${filters.query}”`);
    if (filters.stage !== 'all') activeLabels.push(stageLabel[filters.stage]);
    if (filters.partner_type) activeLabels.push(filters.partner_type.replaceAll('_', ' '));
    if (filters.recipient) activeLabels.push(filters.recipient.replaceAll('_', ' '));
    if (filters.region) activeLabels.push(REGION_LABELS[filters.region] || filters.region.replaceAll('_', ' '));
    const sortLabel = $('#partner-sort')?.selectedOptions?.[0]?.textContent || '';
    const countTarget = $('#prospect-count');
    if (countTarget) countTarget.textContent = `${visible} of ${activeItems.length} active prospect${activeItems.length === 1 ? '' : 's'} shown${activeLabels.length ? ` · ${activeLabels.join(' · ')}` : ''}${sortLabel ? ` · sorted by ${sortLabel.toLowerCase()}` : ''}`;
    const emptyTarget = $('#partner-filter-empty');
    if (emptyTarget) emptyTarget.hidden = activeItems.length === 0 || visible !== 0;
    const hasFilters = Boolean(
      filters.query
      || filters.stage !== 'all'
      || filters.partner_type
      || filters.recipient
      || filters.region
      || filters.sort !== 'fit'
    );
    const clearButton = $('#clear-partner-filters');
    if (clearButton) clearButton.hidden = !hasFilters;
  }
  function outreachSearchText(item) {
    const subjects = (item.drafts || []).map((draft) => draft.subject || '');
    return [
      item.organisation_name, item.partner_type, item.contact_name, item.contact_email,
      item.outreach?.subject, REGION_LABELS[String(item.region || '').toLowerCase()] || '', ...subjects,
    ].join(' ').toLowerCase();
  }
  function filterOutreachProspects() {
    const filters = activeOutreachFilters();
    const container = $('#outreach-prospects');
    if (!container) return;
    const outreachItems = latestProspects.filter((item) => isOutreachStage(stageFor(item)));
    const cards = [...container.querySelectorAll('.partner-card')];
    const cardsById = new Map(cards.map((card) => [String(card.dataset.prospectId), card]));
    const sentAt = (item) => String(item.outreach?.outbox?.sent_at || item.outreach?.approved_at || item.updated_at || '');
    const sorters = {
      follow_up: (a, b) => (
        Number(stageFor(b) === 'follow_up') - Number(stageFor(a) === 'follow_up')
        || sentAt(b).localeCompare(sentAt(a))
        || Number(b.fit_score || 0) - Number(a.fit_score || 0)
      ),
      recent: (a, b) => sentAt(b).localeCompare(sentAt(a)) || Number(b.id || 0) - Number(a.id || 0),
      name: (a, b) => String(a.organisation_name || '').localeCompare(String(b.organisation_name || '')) || Number(a.id || 0) - Number(b.id || 0),
      fit: (a, b) => Number(b.fit_score || 0) - Number(a.fit_score || 0) || sentAt(b).localeCompare(sentAt(a)),
    };
    const matches = (item) => {
      if (filters.filter === 'follow_up' && stageFor(item) !== 'follow_up') return false;
      return !filters.query || outreachSearchText(item).includes(filters.query);
    };
    const sorted = outreachItems.filter(matches).sort(sorters[filters.sort] || sorters.follow_up);
    sorted.forEach((item) => {
      const card = cardsById.get(String(item.id));
      if (card) container.appendChild(card);
    });
    const visibleIds = new Set(sorted.map((item) => String(item.id)));
    cards.forEach((card) => { card.hidden = !visibleIds.has(String(card.dataset.prospectId)); });
    const countTarget = $('#outreach-count');
    if (countTarget) {
      const labels = [];
      if (filters.query) labels.push(`search “${filters.query}”`);
      if (filters.filter === 'follow_up') labels.push('follow-up due');
      if (filters.sort !== 'follow_up') {
        const sortLabel = $('#outreach-sort')?.selectedOptions?.[0]?.textContent || '';
        if (sortLabel) labels.push(`sorted by ${sortLabel.toLowerCase()}`);
      }
      countTarget.textContent = `${sorted.length} of ${outreachItems.length} sent pitch${outreachItems.length === 1 ? '' : 'es'} shown${labels.length ? ` · ${labels.join(' · ')}` : ''}`;
    }
    const emptyTarget = $('#outreach-empty');
    if (emptyTarget) emptyTarget.hidden = outreachItems.length === 0 || sorted.length !== 0;
    const clearButton = $('#clear-outreach-filters');
    if (clearButton) clearButton.hidden = !(filters.query || filters.filter !== 'all' || filters.sort !== 'follow_up');
  }
  function filterProspects({revealStage = false} = {}) {
    filterActiveProspects({revealStage});
    filterOutreachProspects();
  }
  function showAllPartners() {
    if ($('#partner-search')) $('#partner-search').value = '';
    if ($('#partner-type-filter')) $('#partner-type-filter').value = '';
    if ($('#partner-recipient-filter')) $('#partner-recipient-filter').value = '';
    if ($('#partner-region-filter')) $('#partner-region-filter').value = '';
    if ($('#partner-sort')) $('#partner-sort').value = 'fit';
    if ($('#outreach-search')) $('#outreach-search').value = '';
    if ($('#outreach-sort')) $('#outreach-sort').value = 'follow_up';
    setActiveStage('all');
    setOutreachFilter('all');
    filterProspects();
  }
  function revealProspect(id) {
    const card = document.querySelector(`[data-prospect-id="${id}"]`);
    if (!card) return;
    const workflow = card.querySelector('.partner-workflow');
    if (workflow) workflow.open = true;
  }
  function renderNextAction(prospects) {
    const target = $('#partner-next-action');
    if (!target) return;
    const priority = {contact:0, research:1, sources:2, pitch:3, follow_up:0};
    const ranked = prospects
      .filter((item) => !skippedNext.has(String(item.id)) && stageFor(item) !== 'outreach')
      .slice()
      .sort((left, right) => (
        Number(Boolean(right.recommendation?.recommended)) - Number(Boolean(left.recommendation?.recommended))
        || priority[stageFor(left)] - priority[stageFor(right)]
        || Number(right.fit_score || 0) - Number(left.fit_score || 0)
      ));
    const item = ranked[0];
    if (!item) {
      target.innerHTML = '<p class="partner-next-empty">Nothing waiting right now. Autopilot will add new prospects on its next cycle.</p>';
      return;
    }
    const stage = stageFor(item);
    const step = nextStepFor(item, {hasTemplates: latestTemplates.length > 0});
    const why = {
      contact: `No verified recipient yet. Pick the best public candidate or let the engine find one. Team inboxes are fallback only at fit ${roleInboxMinFit}+.`,
      research: 'The recipient needs a current public profile before a personalised pitch.',
      sources: `This pitch needs a second independent source (${item.readiness?.independent_source_domains || 0}/2 domains).`,
      pitch: activeDraftsOf(item).length ? 'A draft is ready for your review and approval.' : 'Evidence is complete; the next step is drafting the pitch.',
      follow_up: `Sent ${Number(item.outreach?.follow_up?.days_since_sent ?? 0)} day(s) ago with no reply. ${item.outreach?.follow_up?.awaiting_approval ? 'A short follow-up is waiting for your review — you still approve before it queues.' : 'A short, polite follow-up is suggested — you still approve before it queues.'}`,
    }[stage];
    const fit = Number(item.fit_score) > 0 ? `Fit ${item.fit_score}/100 · ` : '';
    target.innerHTML = `<div><p class="eyebrow">Next best action · ${escape(stageLabel[stage])}</p><h3>${escape(item.organisation_name)}</h3><p>${escape(why)}</p><p class="field-hint">${escape(fit)}${escape(item.research_summary || 'Research is still being gathered.')}</p></div><div class="partner-next-actions"><button class="primary-button" type="button" data-next-step="${item.id}" data-next-action="${step.action}">${escape(step.label)}</button><button class="ghost-button" type="button" data-skip-next="${item.id}">Skip for now</button></div>`;
  }
  function ensureCardAccessible(prospectId) {
    let card = document.querySelector(`[data-prospect-id="${prospectId}"]`);
    if (!card) return null;
    const item = latestProspects.find((entry) => String(entry.id) === String(prospectId));
    const panel = card.closest('[data-partner-panel]');
    const tab = panel?.dataset.partnerPanel || (item && isOutreachStage(stageFor(item)) ? 'sent' : 'pipeline');
    if (panel?.hidden) activateTab(tab, {scroll: false});
    if (card.hidden) {
      if (tab === 'sent') {
        setOutreachFilter('all');
        if ($('#outreach-search')) $('#outreach-search').value = '';
      } else {
        setActiveStage('all');
        if ($('#partner-recipient-filter')) $('#partner-recipient-filter').value = '';
        if ($('#partner-region-filter')) $('#partner-region-filter').value = '';
      }
      filterProspects();
      card = document.querySelector(`[data-prospect-id="${prospectId}"]`);
      if (card && card.hidden) {
        showAllPartners();
        card = document.querySelector(`[data-prospect-id="${prospectId}"]`);
      }
    }
    return card;
  }
  function openPitchReview(prospectId) {
    const card = ensureCardAccessible(prospectId);
    if (!card || card.hidden) return;
    revealProspect(prospectId);
    card.scrollIntoView({block: 'start', behavior: 'auto'});
    setWorkflowStatus('Pitch opened for review.', 'success');
  }
  async function runNextStep(button, prospectId, action) {
    if (action === 'open') { openPitchReview(prospectId); return; }
    if (button?.disabled) return;
    const config = nextStepMessages[action] || {button: 'Working…', status: 'Working on this partner…', success: 'Next step completed.'};
    const card = button?.closest('.partner-card') || document.querySelector(`[data-prospect-id="${prospectId}"]`);
    setButtonBusy(button, true, config.button);
    setCardBusy(card, true);
    setWorkflowStatus(config.status, 'busy');
    try {
      if (action === 'select-best-contact') await request(`/api/partners/${prospectId}/select-best-contact`, {method:'POST', body:'{}'});
      else if (action === 'automate') await request(`/api/partners/${prospectId}/automate`, {method:'POST', body:'{}'});
      else if (action === 'research-contact') await request(`/api/partners/${prospectId}/research-contact`, {method:'POST', body:'{}'});
      else if (action === 'draft') {
        const templateId = latestTemplates[0]?.id;
        if (!templateId) { revealProspect(prospectId); return; }
        await request(`/api/partners/${prospectId}/draft`, {method:'POST', body:JSON.stringify({template_id: templateId, tone:'warm'})});
      } else if (action === 'follow-up') {
        const item = latestProspects.find((entry) => String(entry.id) === String(prospectId));
        const originalDraftId = item?.outreach?.follow_up?.original_draft_id || item?.outreach?.draft_id;
        if (!originalDraftId) { revealProspect(prospectId); return; }
        await request(`/api/partner-pitches/${originalDraftId}/follow-up`, {method:'POST', body:'{}'});
      } else { openPitchReview(prospectId); return; }
      $('#message').textContent = config.success;
      setWorkflowStatus(config.success, 'success');
      await reloadAndReveal(prospectId, {clearFilters:false, focusSelector: config.focusSelector || ''});
    } catch (error) {
      $('#message').textContent = error.message;
      setWorkflowStatus(error.message, 'error');
    } finally {
      setCardBusy(card, false);
      if (button?.isConnected) setButtonBusy(button, false);
    }
  }
  async function reloadAndReveal(prospectId, {clearFilters = false, focusSelector = '', stageAfter = ''} = {}) {
    const anchorBefore = prospectId ? document.querySelector(`[data-prospect-id="${prospectId}"]`) : null;
    const anchorVisibleBefore = Boolean(anchorBefore && !anchorBefore.hidden && !anchorBefore.closest('[data-partner-panel]')?.hidden);
    const anchorTopBefore = anchorVisibleBefore ? anchorBefore.getBoundingClientRect().top : null;
    const scrollY = window.scrollY;
    const scrollX = window.scrollX;
    if (clearFilters && !prospectId) showAllPartners();
    await load();
    const targetItem = prospectId ? latestProspects.find((entry) => String(entry.id) === String(prospectId)) : null;
    const targetTab = targetItem ? (isOutreachStage(stageFor(targetItem)) ? 'sent' : 'pipeline') : '';
    if (targetTab) activateTab(targetTab, {scroll: false});
    if (stageAfter === 'outreach' || stageAfter === 'follow_up') {
      setOutreachFilter('all');
      if ($('#outreach-search')) $('#outreach-search').value = '';
      filterProspects();
    } else if (stageAfter && stageAfter !== activeStage && targetTab === 'pipeline') {
      setActiveStage(stageAfter);
      filterProspects();
    }
    let card = prospectId ? document.querySelector(`[data-prospect-id="${prospectId}"]`) : null;
    if (card && card.hidden && clearFilters) {
      card = ensureCardAccessible(prospectId);
    }
    if (prospectId) revealProspect(prospectId);
    if (card && !card.hidden && anchorTopBefore !== null) {
      const delta = card.getBoundingClientRect().top - anchorTopBefore;
      if (Math.abs(delta) <= 600) {
        // Keep the active card anchored on screen even if panels above change height.
        window.scrollBy(0, delta);
      } else {
        window.scrollTo({top: scrollY, left: scrollX, behavior: 'auto'});
        const rect = card.getBoundingClientRect();
        if (rect.bottom <= 80 || rect.top >= window.innerHeight - 80) {
          card.scrollIntoView({block: 'nearest', behavior: 'auto'});
        }
      }
    } else if (card && !card.hidden) {
      // Action started from another tab or section (for example Overview): bring the updated card into view.
      card.scrollIntoView({block: 'start', behavior: 'auto'});
    } else {
      window.scrollTo({top: scrollY, left: scrollX, behavior: 'auto'});
    }
    if (focusSelector && card && !card.hidden) {
      const focusTarget = card.querySelector(focusSelector);
      if (focusTarget) {
        const rect = focusTarget.getBoundingClientRect();
        if (rect.top < 80 || rect.top > window.innerHeight - 100) {
          focusTarget.scrollIntoView({block: 'nearest', behavior: 'auto'});
        }
      }
    }
  }
  async function request(url, options = {}) {
    const response = await fetch(url, {...options, headers: {'Content-Type':'application/json','X-CSRF-Token':csrf(), ...(options.headers || {})}});
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || 'Request failed');
    return payload;
  }
  function renderEngineStatus(engine) {
    const target = $('#partner-engine-status');
    if (!target) return;
    const last = engine?.last_run || {};
    const details = last.details || {};
    const errors = Array.isArray(details.errors) ? details.errors : [];
    const running = Boolean(engine?.running);
    const state = running ? 'Researching now' : (last.status ? last.status.replaceAll('_', ' ') : 'Not run yet');
    const stateTone = running ? 'pending' : last.status === 'completed' ? 'success' : last.status ? 'warning' : '';
    const when = last.started_at ? new Date(last.started_at).toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'}) : 'Never';
    const interval = Number(engine?.interval_seconds || 86400);
    const schedule = engine?.enabled ? `Automatic every ${Math.max(1, Math.round(interval / 3600))}h` : 'Manual only';
    const replySync = engine?.reply_sync || {};
    const forwardNote = replySync.forward_to ? ` Matched replies are forwarded to ${replySync.forward_to}.` : '';
    const replyText = replySync.enabled && replySync.configured
      ? (replySync.mode === 'resend_inbound'
        ? `Reply detection is ON via Resend inbound: replies to partner emails are marked automatically and auto-replies are ignored.${forwardNote}`
        : `Reply detection is ON via IMAP and checks the reply mailbox every ${Math.max(1, Math.round(Number(replySync.interval_seconds || 900) / 60))} min.`)
      : 'Reply detection is OFF — replies must be recorded manually.';
    target.innerHTML = `<dl class="partner-engine-grid"><div><dt>State</dt><dd><span class="status-chip ${stateTone}">${escape(state)}</span></dd></div><div><dt>Last run</dt><dd>${escape(when)}</dd></div><div><dt>Schedule</dt><dd>${escape(schedule)}</dd></div><div><dt>Prospects processed</dt><dd>${escape(details.prospects_processed ?? 0)}</dd></div><div><dt>Enriched</dt><dd>${escape(details.enriched ?? 0)}</dd></div><div><dt>Public web</dt><dd>${escape(details.public_web_runs ?? 0)}</dd></div><div><dt>Contact candidates</dt><dd>${escape(details.contact_candidates ?? 0)}</dd></div><div><dt>Auto-selected</dt><dd>${escape(details.auto_selected ?? 0)}</dd></div><div><dt>Team inbox fallbacks</dt><dd>${escape(details.role_inbox_fallbacks ?? 0)}</dd></div><div><dt>Recommended ready</dt><dd>${escape(details.recommended_ready ?? 0)}</dd></div><div><dt>Pitches drafted</dt><dd>${escape(details.drafts_created ?? 0)}</dd></div><div><dt>Follow-ups drafted</dt><dd>${escape(details.follow_ups_created ?? 0)}</dd></div><div><dt>Errors</dt><dd>${escape(errors.length)}</dd></div></dl><p class="field-hint">${escape(engine?.apollo_live_enabled ? 'Apollo live enrichment is enabled for recipient discovery.' : 'Apollo live enrichment is unavailable; public-source research remains available.')} ${escape(engine?.auto_select_high_confidence ? 'Auto-select is ON for one high-confidence named candidate, or a single team-inbox fallback at strong fit; pitches still require approval.' : 'Auto-select is OFF; recipient selection remains manual.')} ${escape(replyText)} The engine never sends or approves a pitch.</p>${errors.length ? `<details class="partner-secondary-tools"><summary>${escape(errors.length)} issue${errors.length === 1 ? '' : 's'} from the last run</summary><ul>${errors.slice(0, 5).map((item) => `<li>${escape(item.error || 'Unknown error')}</li>`).join('')}</ul></details>` : ''}`;
    const button = $('#partner-engine-run');
    if (button) {
      button.disabled = running;
      button.textContent = running ? 'Autopilot running…' : 'Run autopilot now';
    }
  }

  async function pollEngine() {
    for (let attempt = 0; attempt < 90; attempt += 1) {
      const status = await request('/api/partners/engine/status');
      renderEngineStatus(status);
      if (!status.running) {
        await load();
        return status;
      }
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
    return null;
  }

  function renderRecommended(data) {
    const target = $('#partner-recommended-list');
    if (!target) return;
    const items = data.recommended_prospects || [];
    const summary = data.recommendation_summary || {};
    if (!items.length) {
      target.innerHTML = `<p class="empty-state">No recommended partners yet. A partner is recommended only with a verified recipient, at least two independent public sources, and fit ${escape(recommendedMinFit)}+. Team inboxes are a fallback only at fit ${escape(roleInboxMinFit)}+. ${escape(summary.needs_recipient ?? 0)} prospect(s) still need a recipient.</p>`;
      return;
    }
    target.innerHTML = items.map((item) => {
      const rec = item.recommendation || {};
      const step = nextStepFor(item, {hasTemplates: latestTemplates.length > 0});
      const recipientLine = item.contact_email
        ? `<p class="partner-recipient"><strong>${escape(rec.recipient_kind === 'named_person' ? 'Named recipient' : 'Team inbox fallback')}:</strong> ${escape(item.contact_name || 'Partnerships team')} &lt;${escape(item.contact_email)}&gt;</p>`
        : '';
      return `<article class="partner-recommended-card" data-recommended-id="${item.id}"><div class="partner-recommended-topline">${recipientBadge(item)}${tierBadge(item)}<span class="partner-badge">Fit ${escape(item.fit_score)}/100</span><span class="partner-badge">Priority ${escape(rec.priority_score ?? item.priority_score ?? item.fit_score)}</span></div><p class="eyebrow">${escape(String(item.partner_type || '').replaceAll('_', ' '))} · ${escape(item.tier_label || 'Growth partner')}</p><h3>${escape(item.organisation_name)}</h3>${recipientLine}<p>${escape(item.research_summary || 'Evidence-backed partner opportunity.')}</p>${recommendationReasons(item)}<div class="partner-next-actions"><button class="primary-button" type="button" data-next-step="${item.id}" data-next-action="${escape(step.action)}">${escape(step.label)}</button></div></article>`;
    }).join('');
  }
  function overviewWhen(value) {
    if (!value) return '—';
    let raw = String(value);
    if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(raw)) raw = raw.replace(' ', 'T') + 'Z';
    const date = new Date(raw);
    return Number.isNaN(date.getTime()) ? raw : date.toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'});
  }
  function renderOutreachOverview(data) {
    const target = $('#partner-outreach-overview-body');
    if (!target) return;
    const overview = data.outreach_overview || {};
    const emails = overview.emails || [];
    const links = overview.links || [];
    const recent = overview.recent_events || [];
    const pct = (value) => value == null ? '—' : `${escape(value)}%`;
    const statusLabel = (status) => ({
      sent: 'Sent', pending: 'Queued', sending: 'Sending', retrying: 'Retrying',
      failed: 'Failed', dead_letter: 'Dead letter', cancelled: 'Cancelled', not_queued: 'Not queued',
    }[String(status || '').toLowerCase()] || String(status || '').replaceAll('_', ' '));
    const safeUrl = (value) => /^https?:\/\//i.test(String(value || '')) ? escape(value) : '#';
    if (!Number(overview.total_outreach || 0)) {
      target.innerHTML = '<p class="empty-state">No partner emails have been queued or sent yet. Once an approved pitch enters the outbox, opens, link clicks, and link-level performance will appear here.</p>';
      return;
    }
    const kpi = (label, value, hint = '') => `<div class="partner-overview-kpi"><span>${escape(label)}</span><strong>${escape(value)}</strong>${hint ? `<small>${escape(hint)}</small>` : ''}</div>`;
    const kpis = `<div class="partner-overview-kpis">
      ${kpi('Sent', overview.sent ?? 0)}
      ${kpi('Queued / sending', overview.queued ?? 0)}
      ${kpi('Unique opens', `${overview.unique_opens ?? 0} / ${overview.sent ?? 0}`, `${overview.total_opens ?? 0} total events`)}
      ${kpi('Unique clickers', `${overview.unique_clicks ?? 0} / ${overview.sent ?? 0}`, `${overview.total_clicks ?? 0} total clicks`)}
      ${kpi('Open rate', pct(overview.open_rate_pct))}
      ${kpi('Click rate', pct(overview.click_rate_pct))}
      ${kpi('Delivery issues', overview.delivery_issues ?? overview.failed ?? 0, 'bounces, complaints, or failed sends')}
    </div>`;
    const emailRows = emails.length ? emails.slice(0, 30).map((item) => `<tr class="${item.needs_attention ? 'needs-attention' : ''}">
      <td><strong>${escape(item.organisation_name)}</strong><span class="partner-overview-sub">${escape(item.contact_name || '')}${item.contact_email ? ` · ${escape(item.contact_email)}` : ''}</span></td>
      <td>${escape(item.subject || '—')}<span class="partner-overview-sub">${escape(statusLabel(item.outbox_status))}${item.delivery_status && !['accepted', 'delivered', 'queued'].includes(item.delivery_status) ? ` · delivery ${escape(item.delivery_status)}` : ''}${item.needs_attention ? ' · needs attention' : ''}${item.sent_at ? ` · sent ${escape(overviewWhen(item.sent_at))}` : item.queued_at ? ` · queued ${escape(overviewWhen(item.queued_at))}` : ''}${item.last_error ? ` · ${escape(item.last_error)}` : ''}</span></td>
      <td>${escape(item.opens ?? 0)}</td>
      <td>${escape(item.clicks ?? 0)}</td>
      <td>${escape(String(item.latest_outcome?.outcome || 'Not recorded').replaceAll('_', ' '))}</td>
    </tr>`).join('') : '<tr><td colspan="5">No outreach records yet.</td></tr>';
    const linkRows = links.length ? links.slice(0, 40).map((link) => `<tr>
      <td><a href="${safeUrl(link.url)}" target="_blank" rel="noopener">${escape(link.url)}</a></td>
      <td>${escape(link.sent_count ?? 0)}</td>
      <td>${escape(link.clicks ?? 0)}</td>
      <td>${escape(link.unique_prospects ?? 0)}</td>
      <td>${escape(overviewWhen(link.last_clicked_at))}</td>
    </tr>`).join('') : '<tr><td colspan="5">No tracked links in sent emails yet.</td></tr>';
    const events = recent.length ? `<div class="partner-overview-block"><h3>Recent engagement</h3><ul class="partner-overview-event-list">${recent.slice(0, 12).map((event) => `<li><strong>${escape(event.event_type === 'click' ? 'Link click' : 'Email open')}</strong> · ${escape(event.organisation_name || '')} · ${escape(overviewWhen(event.created_at))}${event.target_url ? `<br><a href="${safeUrl(event.target_url)}" target="_blank" rel="noopener">${escape(event.target_url)}</a>` : ''}</li>`).join('')}</ul></div>` : '';
    target.innerHTML = `${kpis}
      <details class="partner-overview-details">
        <summary>Sent emails, tracked links &amp; recent engagement</summary>
        <div class="partner-overview-columns">
        <div class="partner-overview-block">
          <h3>Sent emails &amp; partner engagement</h3>
          <div class="partner-overview-table-wrap"><table class="partner-overview-table">
            <thead><tr><th>Partner / recipient</th><th>Status &amp; subject</th><th>Opens</th><th>Clicks</th><th>Outcome</th></tr></thead>
            <tbody>${emailRows}</tbody>
          </table></div>
        </div>
        <div class="partner-overview-block">
          <h3>Links sent &amp; link clicks</h3>
          <div class="partner-overview-table-wrap"><table class="partner-overview-table">
            <thead><tr><th>Link</th><th>Sent</th><th>Clicks</th><th>People</th><th>Last click</th></tr></thead>
            <tbody>${linkRows}</tbody>
          </table></div>
        </div>
        </div>
        ${events}
      </details>`;
  }
  function renderRegionCoverage(data) {
    const target = $('#partner-region-coverage');
    if (!target) return;
    const regions = data.available_regions || [];
    const total = (data.prospects || []).length;
    const tagged = regions.reduce((sum, item) => sum + Number(item.count || 0), 0);
    const untagged = Math.max(0, total - tagged);
    if (!regions.length) {
      target.innerHTML = '<p class="field-hint">No partner regions tagged yet. Region-aware discovery will add prospects from Africa, Asia, Europe, Latin America, the Middle East, North America, and Oceania.</p>';
      return;
    }
    target.innerHTML = `<p class="eyebrow">Regional coverage</p><p class="field-hint">${regions.length} region${regions.length === 1 ? '' : 's'} represented across ${total} partner record${total === 1 ? '' : 's'}${untagged ? ` · ${untagged} untagged` : ''}. Select a region to review it in the active pipeline.</p><div class="partner-region-chips">${regions.map((item) => `<button class="partner-region-chip" type="button" data-jump-region="${escape(item.value)}"><span>${escape(item.label)}</span><strong>${escape(item.count)}</strong></button>`).join('')}</div>`;
  }
  function renderOverviewStats(data) {
    const target = $('#partner-overview-stats');
    if (!target) return;
    const prospects = data.prospects || [];
    const activeItems = prospects.filter((item) => !isOutreachStage(stageFor(item)));
    const outreachItems = prospects.filter((item) => isOutreachStage(stageFor(item)));
    const countStage = (stage) => activeItems.filter((item) => stageFor(item) === stage).length;
    const recommended = activeItems.filter((item) => item.recommendation?.recommended).length;
    const followUp = outreachItems.filter((item) => stageFor(item) === 'follow_up').length;
    const replies = Number(data.outcome_summary?.counts?.replied || 0);
    const sent = Number(data.outreach_overview?.sent || 0);
    const stat = (label, value, note, attrs) => `<button class="partner-stat" type="button" ${attrs}><span>${escape(label)}</span><strong>${escape(value)}</strong><small>${escape(note)}</small></button>`;
    target.innerHTML = [
      stat('Active prospects', activeItems.length, 'Not sent yet', 'data-jump-tab="pipeline" data-jump-stage="all"'),
      stat('Recommended', recommended, 'Recipient + 2 sources + fit 70+', 'data-jump-tab="pipeline" data-jump-stage="recommended"'),
      stat('Needs recipient', countStage('contact'), 'Find and verify the right person', 'data-jump-tab="pipeline" data-jump-stage="contact"'),
      stat('Needs verification', countStage('research'), 'Confirm the recipient role', 'data-jump-tab="pipeline" data-jump-stage="research"'),
      stat('Needs evidence', countStage('sources'), 'Add a second independent source', 'data-jump-tab="pipeline" data-jump-stage="sources"'),
      stat('Ready to pitch', countStage('pitch'), 'Draft, review and approve', 'data-jump-tab="pipeline" data-jump-stage="pitch"'),
      stat('Sent', sent, 'Approved and queued', 'data-jump-tab="sent" data-outreach-jump="all"'),
      stat('Follow-up due', followUp, 'Sent, no reply yet', 'data-jump-tab="sent" data-outreach-jump="follow_up"'),
      stat('Replies', replies, 'Recorded partner replies', 'data-jump-tab="sent" data-outreach-jump="all"'),
    ].join('');
  }
  async function load() {
    const [data, suggestionData, engine] = await Promise.all([request('/api/partners'), request('/api/partners/suggestions'), request('/api/partners/engine/status')]);
    latestProspects = data.prospects || [];
    latestTemplates = data.pitch_templates || [];
    const policy = data.recommendation_summary?.policy || {};
    roleInboxMinFit = Number(policy.role_inbox_fallback_min_fit || 75);
    recommendedMinFit = Number(policy.recommended_min_fit || 70);
    populatePartnerTypeFilter(
      data.available_partner_types
      || Object.entries(latestProspects.reduce((counts, item) => {
        const key = String(item.partner_type || '').toLowerCase();
        if (key) counts[key] = (counts[key] || 0) + 1;
        return counts;
      }, {})).map(([value, count]) => ({value, label: value.replaceAll('_', ' '), count}))
    );
    populatePartnerRegionFilter(data.available_regions || []);
    renderRegionCoverage(data);
    renderEngineStatus(engine);
    renderRecommended(data);
    renderOutreachOverview(data);
    const reach = data.reach_proof || {};
    const formatCount = (value) => Number(value || 0).toLocaleString();
    const reachSummary = reach.lifetime_downloads_plays_views
      ? `${formatCount(reach.lifetime_downloads_plays_views)} lifetime downloads, plays and views · ${formatCount(reach.countries_reached)} countries · ${formatCount(reach.released_episodes)} released episodes`
      : 'Reach proof is still being collected from connected sources.';
    $('#apollo-provider-status').textContent = data.apollo_live_enabled ? 'Live Apollo decision-maker enrichment is enabled. CSV imports remain previewed and review-only.' : 'Live Apollo enrichment is unavailable or disabled; verified Apollo CSV import and public-source research remain available.';
    const performance = data.pitch_performance || [];
    const outcomeCounts = data.outcome_summary?.counts || {};
    const outcomeLine = Object.keys(outcomeCounts).length ? `<p class="field-hint"><strong>Recorded outreach outcomes:</strong> ${Object.entries(outcomeCounts).map(([key, value]) => `${escape(key.replaceAll('_', ' '))}: ${escape(value)}`).join(' · ')}</p>` : '';
    const qualitySummary = data.quality_summary || {};
    const qualityRows = qualitySummary.by_template_angle || [];
    const qualityLine = qualityRows.length ? `<div class="field-hint"><strong>Review quality (${escape(qualitySummary.total_reviews ?? 0)} reviews):</strong> ${qualityRows.slice(0, 4).map((row) => `${escape(row.angle_title || row.template_id)} — overall ${escape(row.overall)}/5 from ${escape(row.review_count)} review${Number(row.review_count) === 1 ? '' : 's'}`).join(' · ')}</div>` : '<p class="field-hint">No quality reviews recorded yet.</p>';
    $('#pitch-performance').innerHTML = (performance.length ? `<div class="pitch-performance-grid">${performance.map((item) => `<article><strong>${escape(item.angle_title) || escape(item.template_id)}</strong><span>${escape(item.sent ?? item.sample_size ?? 0)} sent · ${escape(item.replies)} replies · ${escape(item.meetings)} meetings · ${escape(item.bookings)} bookings</span><small>${item.reply_rate_pct == null ? '—' : `${escape(item.reply_rate_pct)}% reply`} · ${item.meeting_rate_pct == null ? '—' : `${escape(item.meeting_rate_pct)}% meeting`}</small></article>`).join('')}</div>${performance.some((item) => Number(item.sample_size || 0) >= 3) ? '<p class="field-hint">The engine will favor the strongest recorded angle when no template is explicitly chosen.</p>' : '<p class="field-hint">At least three sends per angle are needed before the engine starts favoring a winner.</p>'}` : '<p>No selected-pitch outcomes yet.</p>') + outcomeLine + qualityLine;
    const lookalikes = data.lookalike_brief || {};
    const segments = lookalikes.segments || [];
    const segmentCard = (segment) => `<article class="lookalike-card"><p class="eyebrow">${escape(String(segment.partner_type || '').replaceAll('_', ' '))}</p><h3>${escape(segment.label)}</h3><p>${escape(segment.why)}</p>${(segment.example_partners || []).length ? `<p><strong>Based on:</strong> ${segment.example_partners.map(escape).join(', ')}</p>` : ''}<div class="lookalike-queries">${(segment.search_queries || []).map((query) => `<a class="preset-chip" target="_blank" rel="noopener" href="https://www.google.com/search?q=${encodeURIComponent(query)}">${escape(query)}</a>`).join('')}</div></article>`;
    const stretch = lookalikes.stretch_segments || [];
    const stretchGoal = lookalikes.stretch_goal || {};
    const stretchHtml = stretch.length ? `<section class="partner-lookalike-stretch"><p class="eyebrow">Stretch goal</p><h3>${escape(stretchGoal.label || 'Breakthrough reach')}</h3><p>${escape(stretchGoal.why || '')}</p>${stretchGoal.quality_gate ? `<p class="field-hint">${escape(stretchGoal.quality_gate)}</p>` : ''}<div class="lookalike-grid">${stretch.map(segmentCard).join('')}</div>${(stretchGoal.principles || []).length ? `<ul>${stretchGoal.principles.map((item) => `<li>${escape(item)}</li>`).join('')}</ul>` : ''}</section>` : '';
    const regionalSegments = lookalikes.regional_segments || [];
    const regionalHtml = regionalSegments.length ? `<section class="partner-lookalike-regions"><h3>Regional discovery prompts</h3><p class="field-hint">English-first research prompts for each region's news edition. These are prompts, not verified organisations.</p><div class="lookalike-grid">${regionalSegments.map((segment) => `<article class="lookalike-card"><p class="eyebrow">${escape(segment.label)}</p>${(segment.example_partners || []).length ? `<p><strong>Based on:</strong> ${segment.example_partners.map(escape).join(', ')}</p>` : ''}<div class="lookalike-queries">${(segment.search_queries || []).map((query) => `<a class="preset-chip" target="_blank" rel="noopener" href="https://www.google.com/search?q=${encodeURIComponent(query)}">${escape(query)}</a>`).join('')}</div></article>`).join('')}</div></section>` : '';
    $('#partner-lookalikes').innerHTML = (segments.length ? `<div class="lookalike-grid">${segments.map(segmentCard).join('')}</div><p class="field-hint">${escape(lookalikes.source_note || 'Verify every source before adding a prospect.')}</p>` : '<p>No lookalike segments yet. Add or enrich a few prospects first.</p>') + stretchHtml + regionalHtml;
    $('#suggestions').innerHTML = suggestionData.suggestions.map((item, index) => `<article class="card"><h3>${escape(item.organisation_name)}</h3><p>${escape(item.research_summary)}</p><p>${item.evidence.length} public sources retained on import.</p><button class="secondary-button" type="button" data-import="${index}">Import for review</button></article>`).join('') || '<p>No current suggestions.</p>';
    const activePipelineItems = latestProspects.filter((item) => !isOutreachStage(stageFor(item)));
    const outreachItems = latestProspects.filter((item) => isOutreachStage(stageFor(item)));
    const stageCounts = activePipelineItems.reduce((counts, item) => { const stage = stageFor(item); counts[stage] = (counts[stage] || 0) + 1; return counts; }, {contact:0, research:0, sources:0, pitch:0});
    const recommendedCount = activePipelineItems.filter((item) => item.recommendation?.recommended).length;
    const allStageCounter = $('[data-stage-count="all"]');
    if (allStageCounter) allStageCounter.textContent = activePipelineItems.length;
    Object.entries(stageCounts).forEach(([stage, count]) => { const counter = $(`[data-stage-count="${stage}"]`); if (counter) counter.textContent = count; });
    const recommendedCounter = $('[data-stage-count="recommended"]');
    if (recommendedCounter) recommendedCounter.textContent = recommendedCount;
    const outreachAllCounter = $('[data-outreach-count="all"]');
    if (outreachAllCounter) outreachAllCounter.textContent = outreachItems.length;
    const followUpCounter = $('[data-outreach-count="follow_up"]');
    if (followUpCounter) followUpCounter.textContent = outreachItems.filter((item) => stageFor(item) === 'follow_up').length;
    renderOverviewStats(data);
    const activeCards = [];
    const outreachCards = [];
    data.prospects.forEach((item) => {
      const id = item.id;
      const stage = stageFor(item);
      const step = nextStepFor(item, {hasTemplates: latestTemplates.length > 0});
      const activeDrafts = (item.drafts || []).filter((draft) => draft.status !== 'retired');
      const selectedDraft = activeDrafts.find((draft) => draft.selected_at || draft.status === 'approved');
      const isOutreach = isOutreachStage(stage);
      const isFollowUp = stage === 'follow_up';
      const outreach = item.outreach || {};
      let next = '';
      let outreachView = null;
      if (isOutreach) {
        const outbox = outreach.outbox || {};
        const outboxLabels = {
          sent: 'Sent', pending: 'Queued — waiting for outbox worker', sending: 'Sending now',
          retrying: 'Retrying delivery', failed: 'Delivery failed — needs attention',
          dead_letter: 'Delivery issue — needs attention', cancelled: 'Cancelled',
        };
        const stateText = outbox.status ? (outboxLabels[outbox.status] || outbox.status) : (
          item.status === 'suppressed' ? 'Opted out / suppressed' : item.status === 'rejected' ? 'Closed / declined' : 'Approved'
        );
        const outreachDraft = (item.drafts || []).find((draft) => Number(draft.id) === Number(outreach.draft_id)) || (item.drafts || []).find((draft) => draft.outbox_id);
        const outSubject = outreach.subject || outreachDraft?.subject || '';
        const outBody = outreachDraft?.body || '';
        const latestOutcome = outreach.latest_outcome || {};
        const outcomeChoices = [['contacted','Contacted'],['replied','Replied'],['meeting','Meeting'],['booked','Booked'],['declined','Declined'],['opted_out','Opted out']];
        const outcomeOptions = outcomeChoices.map(([value, label]) => `<option value="${value}" ${latestOutcome.outcome === value ? 'selected' : ''}>${label}</option>`).join('');
        const whenQueued = outbox.created_at ? new Date(outbox.created_at).toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'}) : '';
        const whenSent = outbox.sent_at ? new Date(outbox.sent_at).toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'}) : '';
        const tracking = outreach.tracking || {};
        const openCount = Number(tracking.opens || 0);
        const clickCount = Number(tracking.clicks || 0);
        const lastOpen = tracking.last_open_at ? new Date(tracking.last_open_at).toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'}) : '';
        const lastClick = tracking.last_click_at ? new Date(tracking.last_click_at).toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'}) : '';
        const clickedUrls = tracking.clicked_urls || [];
        const followUpState = outreach.follow_up || {};
        const followUpDraft = (item.drafts || []).find((draft) => Number(draft.id) === Number(followUpState.draft_id)) || null;
        const followUpPanel = isFollowUp ? `<section class="partner-follow-up" aria-label="Follow-up draft">
          <h4>Follow-up due</h4>
          <p>Sent ${escape(followUpState.days_since_sent ?? 0)} day(s) ago with no reply. A short, polite bump often gets the conversation moving — it still needs your approval before it enters the outbox.</p>
          ${followUpDraft ? `<form data-draft-edit-form="${followUpDraft.id}" class="pitch-editor partner-follow-up-editor"><label>Subject<input name="subject" value="${escape(followUpDraft.subject)}" required></label><label>Email<textarea name="body" required>${escape(followUpDraft.body)}</textarea></label>${followUpDraft.status === 'draft' ? '<button class="secondary-button">Save follow-up edits</button>' : ''}</form>${followUpDraft.status === 'draft' ? `<div class="partner-follow-up-preview">${renderEmailPreviewNode(followUpDraft.id, {label: 'Rendered follow-up email'})}<details class="partner-sent-preview"><summary>Plain-text version</summary><pre>${escape(followUpDraft.body)}</pre></details></div><button class="primary-button" type="button" data-approve-handoff="${followUpDraft.id}">Approve and queue follow-up</button>` : '<p><strong>Follow-up queued — moved back to Sent / Outreach.</strong></p>'}` : `<button class="primary-button" type="button" data-follow-up="${escape(followUpState.original_draft_id || outreach.draft_id || '')}">Draft follow-up</button>`}
          <p class="field-hint">${escape(FOLLOW_UP_PREVIEW_NOTE)}</p>
        </section>` : '';
        const outcomeControl = `<div class="partner-outreach-outcome"><label>Record outcome<select data-outcome-select="${id}">${outcomeOptions}</select></label><button class="secondary-button" type="button" data-outcome="${id}" data-pitch="${escape(outreach.draft_id || '')}">Save outcome</button></div>`;
        const previewBlock = outreachDraft && outBody ? `<details class="partner-sent-preview"><summary>View ${outbox.status === 'sent' ? 'sent' : 'queued'} email</summary>${renderEmailPreviewNode(outreachDraft.id, {label: 'Rendered email'})}<p class="partner-email-preview-label">Plain-text version</p><pre>${escape(outBody)}</pre></details>` : '';
        const threads = item.outreach_recipients || [];
        const threadsBlock = threads.length > 1 ? `<details class="partner-sent-preview"><summary>Individual recipient threads (${escape(threads.length)})</summary><ul>${threads.map((thread) => `<li><strong>${escape(thread.recipient_name || 'Recipient')}</strong> &lt;${escape(thread.recipient_email || '')}&gt; — ${escape(thread.subject || 'No subject')} · ${escape((thread.outbox && thread.outbox.status) || thread.draft_status || 'draft')}${thread.tracking ? ` · ${escape(thread.tracking.opens || 0)} open(s) · ${escape(thread.tracking.clicks || 0)} click(s)` : ''}${thread.latest_outcome ? ` · outcome: ${escape(String(thread.latest_outcome.outcome || '').replaceAll('_', ' '))}` : ''}</li>`).join('')}</ul></details>` : '';
        outreachView = {
          stateText,
          outSubject,
          openCount,
          clickCount,
          latestOutcome,
          whenSent,
          recipientMeta: `${escape(item.contact_name || '')}${item.contact_email ? ` &lt;${escape(item.contact_email)}&gt;` : ''}`,
          outcomeControl,
          followUpPanel,
          detailsBlock: `<dl class="partner-outreach-meta">
            <div><dt>Recipient</dt><dd>${escape(item.contact_name || '')}${item.contact_email ? ` &lt;${escape(item.contact_email)}&gt;` : ''}</dd></div>
            <div><dt>Subject</dt><dd>${escape(outSubject)}</dd></div>
            <div><dt>Outbox</dt><dd>${outbox.id ? `#${escape(outbox.id)} · ${escape(outbox.attempts ?? 0)} attempt${Number(outbox.attempts || 0) === 1 ? '' : 's'}` : '—'}</dd></div>
            <div><dt>Queued</dt><dd>${escape(whenQueued || '—')}</dd></div>
            <div><dt>Sent</dt><dd>${escape(whenSent || '—')}</dd></div>
            <div><dt>Latest outcome</dt><dd>${escape(String(latestOutcome.outcome || 'Not recorded').replaceAll('_', ' '))}</dd></div>
            <div><dt>Email opens</dt><dd>${escape(openCount)}${lastOpen ? ` · last ${escape(lastOpen)}` : ''}</dd></div>
            <div><dt>Link clicks</dt><dd>${escape(clickCount)}${lastClick ? ` · last ${escape(lastClick)}` : ''}</dd></div>
          </dl>
          ${outbox.last_error ? `<p class="message">${escape(outbox.last_error)}</p>` : ''}
          ${clickedUrls.length ? `<details class="partner-sent-preview"><summary>Clicked links (${escape(clickedUrls.length)})</summary><ul>${clickedUrls.map((click) => `<li><a href="${escape(click.url)}" target="_blank" rel="noopener">${escape(click.url)}</a>${click.last_clicked_at ? ` <small>${escape(new Date(click.last_clicked_at).toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'}))}</small>` : ''}</li>`).join('')}</ul></details>` : ''}
          ${previewBlock}
          ${threadsBlock}`,
        };
      } else if (!item.contact_name) {
        const candidates = (item.contact_candidates || []).map((candidate) => {
          const roleInbox = candidate.recipient_kind === 'role_inbox' || !String(candidate.contact_name || '').trim() || /^(partnerships? team|team|press team|media team|communications team)$/i.test(String(candidate.contact_name || '').trim());
          const blockedRole = roleInbox && Number(item.fit_score || 0) < roleInboxMinFit;
          const kindNote = roleInbox ? `Team inbox fallback${blockedRole ? ` — needs fit ${roleInboxMinFit}+` : ''}` : 'Named decision-maker';
          const choose = candidate.contact_email && !blockedRole ? `<button class="secondary-button" type="button" data-select-contact="${id}" data-candidate="${candidate.id}">Choose this recipient</button>` : '';
          return `<article class="recipient-candidate" role="listitem"><div><strong>${escape(candidate.contact_name) || (roleInbox ? 'Team inbox' : 'Unnamed contact')}</strong><span>${escape(candidate.role_title) || 'Role not provided'} · ${escape(kindNote)}</span><span>${escape(candidate.contact_email) || 'Email not returned'} · ${escape(candidate.provider)} · ${escape(candidate.confidence)} confidence</span></div>${choose}</article>`;
        }).join('');
        const roleHints = (item.suggested_roles || []).map((role) => `<code>${escape(role)}</code>`).join(', ');
        next = `<section class="recipient-step"><h4>Choose recipient</h4><p>Select a verified candidate, or add the intended recipient manually. Named people are preferred; team inboxes are fallback only at fit ${escape(roleInboxMinFit)}+.</p>${roleHints ? `<p class="field-hint">Likely decision-maker roles to look for: ${roleHints}.</p>` : ''}${candidates ? `<div class="recipient-candidates" role="list">${candidates}</div><div class="recipient-actions"><button class="secondary-button" type="button" data-select-best-contact="${id}">Select best candidate</button></div>` : '<p class="empty-state">No usable recipient candidates yet. Enrich public sources or add the recipient below.</p>'}<form data-contact-form="${id}" class="guest-form"><label>Name<input name="contact_name" required></label><label>Email<input name="contact_email" type="email" required></label><button class="secondary-button">Save recipient</button></form></section>`;
      }
      else if (item.readiness?.needs_contact_research ?? (!item.contact_research.length && item.recipient_kind !== 'role_inbox')) next = `<p><strong>Next: research ${escape(item.contact_name)}.</strong> This is required before a personalised pitch.</p><button class="secondary-button" type="button" data-research-contact="${id}">Research public profile</button><p>Or add a verified source manually:</p><form data-contact-research-form="${id}" class="guest-form"><input name="contact_name" value="${escape(item.contact_name)}" type="hidden"><label>Source URL<input name="source_url" type="url" required></label><label>Source title<input name="source_title" required></label><label class="full-width">Public factual summary<textarea name="fact_text" required></textarea></label><button class="secondary-button">Save recipient research</button></form>`;
      else if (item.readiness.needs_independent_source) next = `<p><strong>Research needed:</strong> add a second organisation source from a different website before this pitch can be generated. Current independent source domains: ${item.readiness.independent_source_domains}/2.</p><form data-evidence-form="${id}" class="guest-form"><label>Source URL<input name="source_url" type="url" required></label><label>Source title<input name="source_title" required></label><label class="full-width">Public factual summary<textarea name="fact_text" required></textarea></label><button class="secondary-button">Add independent source</button></form>`;
      else {
        const templateOptions = (data.pitch_templates || []).map((template) => `<option value="${escape(template.id)}">${escape(template.name)} — ${escape(template.objective)}</option>`).join('');
        const recipientPicker = recipientPickerHtml(item);
        const generator = `<form data-pitch-generate-form="${id}" class="pitch-controls"><label>Objective<select name="template_id">${templateOptions}</select></label><label>Tone<select name="tone"><option value="warm">Warm</option><option value="conversational">Conversational</option><option value="concise">Concise</option><option value="bold">Bold</option></select></label><button class="primary-button">${activeDrafts.length ? 'Regenerate primary recipient variants' : 'Generate primary recipient variants'}</button></form>`;
        const sources = [...item.evidence, ...item.contact_research].map((source) => `<li><strong>${escape(source.provider) || 'manual'} · ${escape(source.confidence) || 'reviewed'}</strong> — <a href="${escape(source.source_url)}" target="_blank" rel="noopener">${escape(source.source_title) || 'Source'}</a>: ${escape(source.fact_text)}</li>`).join('');
        const draftGroups = [];
        const draftGroupIndex = {};
        activeDrafts.forEach((draft) => {
          const email = String(draft.recipient_email || item.contact_email || '').trim();
          const key = email.toLowerCase() || 'primary';
          if (!draftGroupIndex[key]) {
            draftGroupIndex[key] = {
              key,
              name: draft.recipient_name || item.contact_name || 'Recipient',
              email,
              role: draft.recipient_role || '',
              drafts: [],
            };
            draftGroups.push(draftGroupIndex[key]);
          }
          draftGroupIndex[key].drafts.push(draft);
        });
        const groupSections = draftGroups.map((group) => {
          const groupSelected = group.drafts.find((draft) => draft.selected_at) || group.drafts.find((draft) => draft.status === 'approved') || (group.drafts.length === 1 ? group.drafts[0] : null);
          const variants = group.drafts.map((draft) => `<article class="pitch-variant ${Number(draft.id) === Number(groupSelected?.id) ? 'is-selected' : ''}"><p class="eyebrow">${escape(draft.template_id)} · ${escape(draft.tone)}</p><h4>${escape(draft.angle_title) || 'Partnership angle'}</h4><p>${escape(draft.angle_rationale) || 'Grounded in the retained prospect evidence.'}</p><form data-draft-edit-form="${draft.id}" class="pitch-editor"><label>Subject<input name="subject" value="${escape(draft.subject)}" ${draft.status !== 'draft' ? 'disabled' : ''}></label><label>Email<textarea name="body" ${draft.status !== 'draft' ? 'disabled' : ''}>${escape(draft.body)}</textarea></label>${draft.status === 'draft' ? `<button class="secondary-button">Save edits</button>` : ''}</form>${draft.status === 'draft' ? `<button class="primary-button" type="button" data-select-draft="${draft.id}">Select this variant</button>` : `<span class="partner-badge">${escape(draft.status)}</span>`}<p>${(draft.outcomes || []).map((outcome) => escape(outcome.outcome)).join(' · ')}</p></article>`).join('');
          const draftReviews = (item.quality_reviews || []).filter((review) => !review.pitch_draft_id || Number(review.pitch_draft_id) === Number(groupSelected?.id));
          const savedReviews = draftReviews.length ? `<div class="field-hint"><strong>Saved quality reviews:</strong> ${draftReviews.slice(0, 3).map((review) => `overall ${escape(review.overall)}/5 (evidence ${escape(review.evidence_accuracy)}, personalization ${escape(review.personalization)}, clarity ${escape(review.clarity)}, compliance ${escape(review.compliance)})`).join(' · ')}</div>` : '';
          const qualityForm = groupSelected ? `<form data-quality-review-form="${groupSelected.id}" class="guest-form quality-review-form"><h4>Review quality</h4><label>Evidence accuracy<select name="evidence_accuracy"><option value="5">5 — excellent</option><option value="4">4 — good</option><option value="3" selected>3 — adequate</option><option value="2">2 — weak</option><option value="1">1 — poor</option></select></label><label>Personalization<select name="personalization"><option value="5">5 — excellent</option><option value="4" selected>4 — good</option><option value="3">3 — adequate</option><option value="2">2 — weak</option><option value="1">1 — poor</option></select></label><label>Clarity<select name="clarity"><option value="5">5 — excellent</option><option value="4" selected>4 — good</option><option value="3">3 — adequate</option><option value="2">2 — weak</option><option value="1">1 — poor</option></select></label><label>Compliance<select name="compliance"><option value="5" selected>5 — safe</option><option value="4">4 — minor note</option><option value="3">3 — review needed</option><option value="2">2 — concern</option><option value="1">1 — unsafe</option></select></label><label class="full-width">Review notes<input name="notes" placeholder="What worked or what should change?"></label><button class="secondary-button">Save quality review</button></form>${savedReviews}` : '';
          const finalPreview = groupSelected ? `<section class="final-pitch-preview"><h4>Final send preview</h4><dl><dt>Recipient</dt><dd>${escape(group.name)} &lt;${escape(group.email)}&gt;</dd><dt>Subject</dt><dd>${escape(groupSelected.subject)}</dd><dt>Objective</dt><dd>${escape(groupSelected.objective)}</dd></dl>${renderEmailPreviewNode(groupSelected.id, {label: 'Rendered email as it will send'})}<details class="partner-sent-preview"><summary>Plain-text version</summary><pre>${escape(groupSelected.body)}</pre></details><p class="field-hint">${escape(FOLLOW_UP_PREVIEW_NOTE)}</p>${qualityForm}${groupSelected.status === 'draft' ? `<button class="primary-button" type="button" data-approve-handoff="${groupSelected.id}">Approve and queue email for ${escape(group.name)}</button>` : groupSelected.outbox_id ? `<p><strong>Queued in the reliable email outbox for ${escape(group.email)}.</strong></p>` : `<button class="primary-button" type="button" data-handoff="${groupSelected.id}">Queue approved email for ${escape(group.name)}</button>`}</section>` : `<p class="field-hint">Select one variant for ${escape(group.name)} to preview and approve their individual email.</p>`;
          return `<section class="recipient-draft-group" data-recipient-email="${escape(group.email)}"><div class="recipient-draft-header"><h4>${escape(group.name)} &lt;${escape(group.email)}&gt;</h4>${group.role ? `<p class="field-hint">${escape(group.role)}</p>` : ''}</div><div class="pitch-variant-grid">${variants}</div>${finalPreview}</section>`;
        }).join('');
        const finalPreview = groupSections || '';
        next = `<section class="pitch-studio"><h3>Pitch Studio</h3>${recipientPicker}${generator}<div class="recipient-draft-list">${finalPreview}</div><details><summary>Sources used</summary><ul>${sources}</ul></details></section>`;
      }
      const rationale = item.strategy?.rationale ? `<p><strong>Analysis:</strong> ${escape(item.strategy.rationale)}</p>` : '';
      const latestCoverage = Object.values((item.source_coverage || []).reduce((providers, run) => { if (!providers[run.provider]) providers[run.provider] = run; return providers; }, {}));
      const coverage = latestCoverage.length ? `<div class="source-coverage" aria-label="Source coverage">${latestCoverage.map((run) => `<span class="source-status ${escape(run.status)}">${escape(run.provider)} · ${escape(run.status)}${run.result_count ? ` (${run.result_count})` : run.error_code === 'no_results' ? ' (0 matches)' : ''}</span>`).join('')}</div>` : '<p>No multi-source enrichment run yet.</p>';
      const score = Number(item.fit_score) > 0 ? `Fit ${escape(item.fit_score)}/100` : 'Not scored';
      const rec = item.recommendation || {};
      const search = escape(`${item.organisation_name} ${item.partner_type} ${item.contact_name || ''} ${item.contact_email || ''} ${item.tier || ''}`.toLowerCase());
      const recipient = item.contact_name ? `<p class="partner-recipient"><strong>Recipient:</strong> ${escape(item.contact_name)}${item.contact_email ? ` &lt;${escape(item.contact_email)}&gt;` : ''}<span class="partner-recipient-detail">${escape(recipientKindLabel(rec.recipient_kind || item.recipient_kind))}${rec.recommended ? ' · Recommended' : ''}${rec.role_inbox_fallback ? ` · Team inbox fallback (fit ${escape(roleInboxMinFit)}+)` : ''}</span></p>` : '';
      const recipientConflicts = item.recipient_conflicts || [];
      const conflictWarning = recipientConflicts.length
        ? `<p class="partner-conflict-warning" role="note"><strong>Shared recipient:</strong> also used by ${recipientConflicts.map((conflict) => `${escape(conflict.organisation_name)}${conflict.has_active_outreach ? ' (active outreach — handoff is blocked until that outreach closes)' : ''}`).join(', ')}. A second email to the same address is blocked while another outreach is active.</p>`
        : '';
      const reasons = (rec.reasons || []).length ? `<div class="partner-recommendation-reasons"><strong>${rec.recommended ? 'Why recommended' : 'Recommendation status'}</strong>${recommendationReasons(item)}</div>` : '';
      const evidenceHealth = item.evidence_health || {};
      const evidenceNote = Number(evidenceHealth.review_required || 0) || Number(evidenceHealth.stale || 0) ? ` · ${escape(evidenceHealth.fit_ready ?? 0)} verified/fresh, ${escape(evidenceHealth.review_required ?? 0)} review-required, ${escape(evidenceHealth.stale ?? 0)} stale` : '';
      const facts = `<dl class="partner-facts"><div><dt>Evidence</dt><dd>${item.evidence.length} source${item.evidence.length === 1 ? '' : 's'} · ${item.readiness.independent_source_domains}/2 domains${evidenceNote}</dd></div><div><dt>Recipient research</dt><dd>${item.contact_research.length ? 'Verified' : (item.recipient_kind === 'role_inbox' ? 'Team inbox fallback' : 'Needed')}</dd></div><div><dt>Pitch drafts</dt><dd>${item.drafts.length || 'None'}</dd></div><div><dt>Audience proof</dt><dd>${reach.lifetime_downloads_plays_views ? `${formatCount(reach.lifetime_downloads_plays_views)} lifetime · ${formatCount(reach.countries_reached)} countries` : 'Building'}</dd></div></dl>`;
      const sponsorBrief = `<details class="sponsor-brief"><summary>Sponsor brief & audience proof</summary><dl><div><dt>Why this sponsor</dt><dd>${escape(item.strategy?.rationale || item.research_summary || 'Evidence is still being gathered.')}</dd></div><div><dt>Audience proof</dt><dd>${escape(reachSummary)}</dd></div><div><dt>Recommended ask</dt><dd>${escape(stageHelp[stage])}</dd></div></dl>${reach.source_note ? `<p class="field-hint">${escape(reach.source_note)}</p>` : ''}</details>`;
      const secondaryTools = `<details class="partner-secondary-tools"><summary>Research and scoring details</summary><div>${rationale}<p>${item.evidence.length} organisation source(s) across ${item.readiness.independent_source_domains} domain(s); ${item.contact_research.length} recipient source(s); ${item.drafts.length} draft(s).</p>${coverage}${isOutreach ? '' : `<div class="partner-actions"><button class="secondary-button" type="button" data-automate="${id}">Enrich public sources</button><button class="secondary-button" type="button" data-analyze="${id}">Refresh fit</button></div>`}</div></details>`;
      if (isOutreach) {
        const view = outreachView || {};
        const outcomeTone = ['replied', 'meeting', 'booked'].includes(view.latestOutcome?.outcome) ? ' is-named' : (['opted_out', 'bounced', 'complained', 'declined'].includes(view.latestOutcome?.outcome) ? ' is-missing' : '');
        outreachCards.push(`<article class="card partner-card partner-outreach-card" data-prospect-id="${id}" data-stage="${stage}" data-search="${search}">
          <div class="partner-card-header">
            <div>
              <p class="eyebrow">${escape(item.partner_type).replaceAll('_', ' ')} · ${escape(item.tier_label || 'Outreach')}</p>
              <h3>${escape(item.organisation_name)}</h3>
              <p class="partner-card-meta">${view.recipientMeta || ''}${view.outSubject ? ` · ${escape(view.outSubject)}` : ''}</p>
              <div class="partner-card-badges"><span class="partner-badge ${outreach?.outbox?.status === 'sent' ? 'is-named' : 'is-role'}">${escape(view.stateText || '')}</span><span class="partner-badge">${escape(view.openCount ?? 0)} open${Number(view.openCount) === 1 ? '' : 's'}</span><span class="partner-badge">${escape(view.clickCount ?? 0)} click${Number(view.clickCount) === 1 ? '' : 's'}</span><span class="partner-badge${outcomeTone}">Outcome: ${escape(String(view.latestOutcome?.outcome || 'not recorded').replaceAll('_', ' '))}</span>${regionText(item) ? `<span class="partner-badge is-region">${escape(regionText(item))}</span>` : ''}</div>
            </div>
            <div class="partner-card-aside"><span class="partner-stage">${stageLabel[stage]}</span>${view.whenSent ? `<small class="partner-stage-date">Sent ${escape(view.whenSent)}</small>` : ''}</div>
          </div>
          ${conflictWarning}
          <p class="partner-summary">${escape(item.research_summary) || 'No research summary yet.'}</p>
          <section class="partner-outreach-state" aria-label="Outreach controls">${view.outcomeControl || ''}</section>
          ${view.followUpPanel || ''}
          <details class="partner-outreach-details">
            <summary><span><strong>Sent email, delivery &amp; tracking details</strong><small>Recipient, delivery status, opens, clicks, clicked links, sent preview and research trace</small></span></summary>
            <div class="partner-outreach-detail-body">${view.detailsBlock || ''}${secondaryTools}</div>
          </details>
        </article>`);
        return;
      }
      const recipientSummary = item.contact_name
        ? `${escape(item.contact_name)}${item.contact_email ? ` &lt;${escape(item.contact_email)}&gt;` : ''}`
        : 'No recipient yet';
      activeCards.push(`<article class="card partner-card partner-pipeline-card" data-prospect-id="${id}" data-stage="${stage}" data-search="${search}">
        <div class="partner-card-header">
          <div>
            <p class="eyebrow">${escape(item.partner_type).replaceAll('_', ' ')} · ${escape(item.tier_label || 'Emerging')}</p>
            <h3>${escape(item.organisation_name)}</h3>
            <p class="partner-card-meta">${recipientSummary} · ${score} · ${escape(item.confidence)} confidence</p>
            <div class="partner-card-badges">${recipientBadge(item)}${tierBadge(item)}<span class="partner-badge">${escape(stageLabel[stage])}</span>${regionText(item) ? `<span class="partner-badge is-region">${escape(regionText(item))}</span>` : ''}</div>
          </div>
          <div class="partner-card-aside"><button class="primary-button" type="button" data-next-step="${id}" data-next-action="${escape(step.action)}">${escape(step.label)}</button></div>
        </div>
        <p class="partner-summary">${escape(item.research_summary) || 'No research summary yet.'}</p>
        ${conflictWarning}
        <details class="partner-workflow">
          <summary><span><strong>Continue: ${stageLabel[stage]}</strong><small>${stageHelp[stage]}</small></span></summary>
          <div class="partner-workflow-body">${recipient}${reasons}${facts}${sponsorBrief}${next}${secondaryTools}</div>
        </details>
      </article>`);
    });
    $('#prospects').innerHTML = activeCards.length ? activeCards.join('') : '<p class="empty-state">No active prospects waiting right now. Discover new partners or check Sent / Outreach.</p>';
    $('#outreach-prospects').innerHTML = outreachCards.length ? outreachCards.join('') : '<p class="empty-state">No sent partner emails yet. Approved pitches appear here automatically.</p>';
    filterProspects();
    renderNextAction(data.prospects);
    hydrateEmailPreviews().catch(() => {});
  }
  $('#partner-next-action').addEventListener('click', async (event) => {
    const skip = event.target.closest('[data-skip-next]');
    if (skip) {
      skippedNext.add(String(skip.dataset.skipNext));
      renderNextAction(latestProspects);
      return;
    }
    const button = event.target.closest('[data-next-step]');
    if (!button) return;
    await runNextStep(button, button.dataset.nextStep, button.dataset.nextAction);
  });
  $('#partner-recommended-list')?.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-next-step]');
    if (!button) return;
    await runNextStep(button, button.dataset.nextStep, button.dataset.nextAction);
  });
  $('#suggestions').addEventListener('click', async (event) => {
    const button = event.target.closest('[data-import]');
    if (!button || button.disabled) return;
    setButtonBusy(button, true, 'Importing…');
    setWorkflowStatus('Importing the research suggestion for review…', 'busy');
    try {
      const result = await request(`/api/partners/suggestions/${button.dataset.import}/import`, {method:'POST', body:'{}'});
      $('#message').textContent = 'Suggestion imported for review.';
      setWorkflowStatus('Suggestion imported for review.', 'success');
      await reloadAndReveal(result.id, {clearFilters:true});
    } catch (error) {
      $('#message').textContent = error.message;
      setWorkflowStatus(error.message, 'error');
    } finally {
      if (button.isConnected) setButtonBusy(button, false);
    }
  });
  async function handleProspectSubmit(event) {
    const form = event.target;
    const id = form.dataset.contactForm || form.dataset.contactResearchForm || form.dataset.evidenceForm;
    const draftId = form.dataset.draftEditForm;
    const generateId = form.dataset.pitchGenerateForm;
    const qualityReviewId = form.dataset.qualityReviewForm;
    if (!id && !draftId && !generateId && !qualityReviewId) return;
    event.preventDefault();
    if (form.dataset.submitting === 'true') return;
    const action = formActionFor(form);
    if (!action) return;
    const prospectId = form.closest('.partner-card')?.dataset.prospectId;
    const submitButton = form.querySelector('button');
    const card = form.closest('.partner-card');
    form.dataset.submitting = 'true';
    setButtonBusy(submitButton, true, action.busy);
    setCardBusy(card, true);
    setWorkflowStatus(action.status, 'busy');
    try {
      await request(action.url, {method:'POST', body:JSON.stringify(Object.fromEntries(new FormData(form)))});
      $('#message').textContent = action.success;
      setWorkflowStatus(action.success, 'success');
      await reloadAndReveal(prospectId, {clearFilters:false, focusSelector: action.focusSelector || '', stageAfter: action.stageAfter || ''});
    } catch (error) {
      $('#message').textContent = error.message;
      setWorkflowStatus(error.message, 'error');
      setCardBusy(card, false);
      if (submitButton?.isConnected) setButtonBusy(submitButton, false);
    } finally {
      delete form.dataset.submitting;
    }
  }
  async function handleProspectClick(event) {
    const button = event.target.closest('[data-next-step], [data-review], [data-outcome], [data-research-contact], [data-automate], [data-analyze], [data-select-contact], [data-select-best-contact], [data-select-draft], [data-approve-handoff], [data-handoff], [data-follow-up], [data-draft-candidate], [data-draft-all-recipients]');
    if (!button || button.disabled) return;
    const prospectId = button.closest('.partner-card')?.dataset.prospectId;
    if (button.dataset.nextStep) {
      await runNextStep(button, button.dataset.nextStep, button.dataset.nextAction);
      return;
    }
    const action = clickActionFor(button);
    if (!action) return;
    if (action.error) {
      $('#message').textContent = action.error;
      setWorkflowStatus(action.error, 'error');
      return;
    }
    const card = button.closest('.partner-card');
    setButtonBusy(button, true, action.busy);
    setCardBusy(card, true);
    setWorkflowStatus(action.status, 'busy');
    try {
      await request(action.url, {method:'POST', body:action.body});
      $('#message').textContent = action.success;
      setWorkflowStatus(action.success, 'success');
      const changesStage = button.dataset.selectContact || button.dataset.selectBestContact || button.dataset.researchContact || button.dataset.selectDraft || button.dataset.approveHandoff || button.dataset.handoff || button.dataset.followUp;
      await reloadAndReveal(prospectId, {clearFilters:Boolean(changesStage), focusSelector: action.focusSelector || '', stageAfter: action.stageAfter || ''});
    } catch (error) {
      $('#message').textContent = error.message;
      setWorkflowStatus(error.message, 'error');
      setCardBusy(card, false);
      if (button.isConnected) setButtonBusy(button, false);
    }
  }
  $('#prospects').addEventListener('submit', handleProspectSubmit);
  $('#outreach-prospects').addEventListener('submit', handleProspectSubmit);
  $('#prospects').addEventListener('click', handleProspectClick);
  $('#outreach-prospects').addEventListener('click', handleProspectClick);
  $('#prospect-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const target = event.currentTarget;
    const form = new FormData(target);
    const submitButton = target.querySelector('button');
    setButtonBusy(submitButton, true, 'Creating record…');
    setWorkflowStatus('Creating the partner research record…', 'busy');
    try {
      const result = await request('/api/partners', {method:'POST', body:JSON.stringify(Object.fromEntries(form))});
      $('#message').textContent = 'Research record created.';
      setWorkflowStatus('Research record created — opening it in the review queue.', 'success');
      target.reset();
      await reloadAndReveal(result.id, {clearFilters:true});
    } catch (error) {
      $('#message').textContent = error.message;
      setWorkflowStatus(error.message, 'error');
      if (submitButton?.isConnected) setButtonBusy(submitButton, false);
    }
  });
  $('#partner-search').addEventListener('input', filterProspects);
  $('#partner-sort')?.addEventListener('change', () => filterProspects());
  $('#partner-type-filter')?.addEventListener('change', () => filterProspects());
  $('#partner-recipient-filter')?.addEventListener('change', () => filterProspects());
  $('#partner-region-filter')?.addEventListener('change', () => filterProspects());
  $('#partner-region-coverage')?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-jump-region]');
    if (!button) return;
    activateTab('pipeline', {scroll: false});
    setActiveStage('all');
    if ($('#partner-region-filter')) $('#partner-region-filter').value = button.dataset.jumpRegion;
    filterProspects();
    document.querySelector('#partner-review-queue')?.scrollIntoView({block: 'start'});
    setWorkflowStatus(`Showing ${button.querySelector('span')?.textContent || 'region'} partners.`, 'success');
  });
  $('#outreach-search')?.addEventListener('input', () => filterOutreachProspects());
  $('#outreach-sort')?.addEventListener('change', () => filterOutreachProspects());
  $('#clear-outreach-filters')?.addEventListener('click', () => {
    if ($('#outreach-search')) $('#outreach-search').value = '';
    if ($('#outreach-sort')) $('#outreach-sort').value = 'follow_up';
    setOutreachFilter('all');
    filterOutreachProspects();
  });
  $('#partner-outreach-filters')?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-outreach-filter]');
    if (!button) return;
    setOutreachFilter(button.dataset.outreachFilter);
    filterOutreachProspects();
    document.querySelector('#partner-sent-list-panel')?.scrollIntoView({block: 'start'});
  });
  $('#partner-overview-stats')?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-jump-tab]');
    if (!button) return;
    const tab = button.dataset.jumpTab;
    const label = button.querySelector('span')?.textContent || 'View';
    activateTab(tab, {scroll: false});
    if (tab === 'pipeline') {
      setActiveStage(button.dataset.jumpStage || 'all');
      filterProspects();
      document.querySelector('#partner-review-queue')?.scrollIntoView({block: 'start'});
    } else if (tab === 'sent') {
      setOutreachFilter(button.dataset.outreachJump || 'all');
      filterProspects();
      document.querySelector('#partner-sent-list-panel')?.scrollIntoView({block: 'start'});
    }
    setWorkflowStatus(`Opened: ${label}.`, 'success');
  });
  $('#partner-workspace-tabs')?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-partner-tab]');
    if (!button) return;
    activateTab(button.dataset.partnerTab, {scroll: true});
  });
  $('#partner-workspace-tabs')?.addEventListener('keydown', (event) => {
    const current = event.target.closest('[data-partner-tab]');
    if (!current || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const index = PARTNER_TABS.indexOf(activeTab);
    let nextIndex = index;
    if (event.key === 'ArrowRight') nextIndex = (index + 1) % PARTNER_TABS.length;
    else if (event.key === 'ArrowLeft') nextIndex = (index - 1 + PARTNER_TABS.length) % PARTNER_TABS.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = PARTNER_TABS.length - 1;
    const nextTab = PARTNER_TABS[nextIndex];
    activateTab(nextTab, {scroll: true});
    document.querySelector(`[data-partner-tab="${nextTab}"]`)?.focus();
  });
  window.addEventListener('hashchange', () => {
    const hashTab = (location.hash || '').replace(/^#/, '');
    if (PARTNER_TABS.includes(hashTab) && hashTab !== activeTab) activateTab(hashTab, {updateHash: false});
  });
  $('#partner-engine-run')?.addEventListener('click', async () => {
    const button = $('#partner-engine-run');
    setButtonBusy(button, true, 'Autopilot running…');
    $('#message').textContent = 'Autopilot started. Researching sources and preparing review items…';
    setWorkflowStatus('Autopilot is researching sources and preparing review items… this can take a moment.', 'busy');
    try {
      const result = await request('/api/partners/engine/run', {method:'POST', body:'{}'});
      if (result.status === 'running') {
        $('#message').textContent = 'Autopilot is already running.';
        setWorkflowStatus('Autopilot is already running — waiting for the current cycle to finish…', 'busy');
      }
      await pollEngine();
      $('#message').textContent = 'Autopilot finished. Review the new evidence, recipients, and drafts below.';
      setWorkflowStatus('Autopilot finished — review the updated evidence, recipients, and drafts.', 'success');
    } catch (error) {
      $('#message').textContent = error.message;
      setWorkflowStatus(error.message, 'error');
    } finally {
      if (button?.isConnected) setButtonBusy(button, false);
    }
  });
  $('#partner-stage-filters').addEventListener('click', (event) => {
    const button = event.target.closest('[data-stage-filter]');
    if (!button) return;
    setActiveStage(button.dataset.stageFilter);
    filterProspects({revealStage:true});
    $('#partner-review-queue').scrollIntoView({block:'start'});
  });
  $('#clear-partner-filters').addEventListener('click', showAllPartners);
  $('#apollo-import-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const target = event.currentTarget;
    const file = target.elements.apollo_csv.files[0];
    if (!file) return;
    const summary = $('#apollo-import-summary');
    const submitButton = target.querySelector('button');
    try {
      const csvText = await file.text();
      const preview = await request('/api/partners/apollo-import/preview', {method:'POST', body:JSON.stringify({csv_text:csvText})});
      summary.textContent = `${preview.usable_contacts} usable contacts across ${preview.organisations} organisations; ${preview.high_confidence} high-confidence and ${preview.catch_all} catch-all addresses.`;
      if (!window.confirm(`Import Apollo contacts?\n\n${preview.usable_contacts} candidates across ${preview.organisations} organisations.\n${preview.catch_all} catch-all addresses will be marked medium confidence.\nNo recipient will be selected and no email will be sent.`)) return;
      setButtonBusy(submitButton, true, 'Importing…');
      setWorkflowStatus('Importing Apollo candidates for review…', 'busy');
      const result = await request('/api/partners/apollo-import', {method:'POST', body:JSON.stringify({csv_text:csvText})});
      summary.textContent = `Imported ${result.added_candidates} candidates and created ${result.created_prospects} research records; ${result.skipped} duplicates or suppressed contacts skipped.`;
      setWorkflowStatus('Apollo contacts imported for review.', 'success');
      target.reset();
      await load();
    } catch (error) {
      summary.textContent = error.message;
      setWorkflowStatus(error.message, 'error');
    } finally {
      if (submitButton?.isConnected) setButtonBusy(submitButton, false);
    }
  });
  const initialTab = (location.hash || '').replace(/^#/, '');
  activateTab(PARTNER_TABS.includes(initialTab) ? initialTab : 'overview', {updateHash: false});
  load().catch((error) => {
    $('#suggestions').textContent = `Could not load research suggestions: ${error.message}`;
    $('#prospects').textContent = `Could not load prospects: ${error.message}`;
    if ($('#outreach-prospects')) $('#outreach-prospects').textContent = `Could not load sent pitches: ${error.message}`;
  });
})();
