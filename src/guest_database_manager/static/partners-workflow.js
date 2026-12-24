(function exposePartnerWorkflow(root) {
  const stageFor = (item) => {
    const pendingRecipientDrafts = (item.drafts || []).filter((draft) => (
      !draft.outbox_id && !draft.follow_up_of_draft_id
      && ['draft', 'approved'].includes(String(draft.status || ''))
    ));
    if (pendingRecipientDrafts.length) return 'pitch';
    if (item.outreach?.is_outreach) {
      return item.outreach?.follow_up?.due ? 'follow_up' : 'outreach';
    }
    if (item.readiness?.needs_recipient === true && !item.readiness?.role_inbox_fallback) return 'contact';
    if (!String(item.contact_name || '').trim()) return 'contact';
    const needsResearch = typeof item.readiness?.needs_contact_research === 'boolean'
      ? item.readiness.needs_contact_research
      : !(item.contact_research || []).length && item.recipient_kind !== 'role_inbox';
    if (needsResearch) return 'research';
    if (item.readiness?.needs_independent_source) return 'sources';
    return 'pitch';
  };

  const matchesFilters = (item, query = '', stage = 'all', filters = {}) => {
    const normalizedQuery = String(query).trim().toLowerCase();
    const partnerType = String(filters.partner_type || '').trim().toLowerCase();
    const recipient = String(filters.recipient || '').trim().toLowerCase();
    const region = String(filters.region || '').trim().toLowerCase();
    const recommendation = item.recommendation || {};
    const candidates = (item.contact_candidates || []).filter((candidate) => candidate && candidate.contact_email);
    const hasRecipient = Boolean(String(item.contact_name || '').trim());
    const searchable = [
      item.organisation_name,
      item.partner_type,
      item.contact_name,
      item.contact_email,
      item.research_summary,
      item.website,
      item.region,
      ...candidates.flatMap((candidate) => [candidate.contact_name, candidate.contact_email, candidate.role_title]),
    ].map((value) => String(value || '').toLowerCase()).join(' ');
    if (partnerType && String(item.partner_type || '').toLowerCase() !== partnerType) return false;
    if (region && String(item.region || '').toLowerCase() !== region) return false;
    if (recipient === 'has_recipient' && !hasRecipient) return false;
    if (recipient === 'needs_recipient' && hasRecipient) return false;
    if (recipient === 'has_candidates' && !candidates.length) return false;
    if (recipient === 'needs_candidates' && candidates.length) return false;
    if (recipient === 'recommended' && !recommendation.recommended) return false;
    if (recipient === 'named_recipient' && !(recommendation.recipient_kind === 'named_person' && recommendation.has_recipient)) return false;
    if (recipient === 'role_inbox_fallback' && !recommendation.role_inbox_fallback) return false;
    if (stage === 'recommended') {
      if (!recommendation.recommended) return false;
    } else if (stage !== 'all' && stageFor(item) !== stage) {
      return false;
    }
    return (!normalizedQuery || searchable.includes(normalizedQuery));
  };

  const sortProspects = (items, sort = 'fit') => {
    const confidenceRank = {high: 3, medium: 2, low: 1};
    const stageRank = {contact: 0, research: 1, sources: 2, pitch: 3, follow_up: 4, outreach: 5};
    const list = [...(items || [])];
    const fit = (item) => Number(item.fit_score || 0);
    const updated = (item) => String(item.updated_at || '');
    const id = (item) => Number(item.id || 0);
    if (sort === 'fit_asc') {
      return list.sort((a, b) => fit(a) - fit(b) || updated(a).localeCompare(updated(b)) || id(a) - id(b));
    }
    if (sort === 'recent') {
      return list.sort((a, b) => updated(b).localeCompare(updated(a)) || id(b) - id(a));
    }
    if (sort === 'name') {
      return list.sort((a, b) => String(a.organisation_name || '').localeCompare(String(b.organisation_name || '')) || id(a) - id(b));
    }
    if (sort === 'confidence') {
      return list.sort((a, b) => (
        (confidenceRank[String(b.confidence || '').toLowerCase()] || 0)
        - (confidenceRank[String(a.confidence || '').toLowerCase()] || 0)
        || fit(b) - fit(a)
        || updated(b).localeCompare(updated(a))
        || id(b) - id(a)
      ));
    }
    if (sort === 'stage') {
      return list.sort((a, b) => (
        (stageRank[stageFor(a)] ?? 9) - (stageRank[stageFor(b)] ?? 9)
        || fit(b) - fit(a)
        || id(a) - id(b)
      ));
    }
    if (sort === 'priority') {
      return list.sort((a, b) => (
        Number(b.recommendation?.priority_score || 0) - Number(a.recommendation?.priority_score || 0)
        || fit(b) - fit(a)
        || updated(b).localeCompare(updated(a))
        || id(b) - id(a)
      ));
    }
    return list.sort((a, b) => fit(b) - fit(a) || updated(b).localeCompare(updated(a)) || id(b) - id(a));
  };

  const nextStepFor = (item, {hasTemplates = false} = {}) => {
    const stage = stageFor(item);
    if (stage === 'outreach') return {action: 'open', label: 'Outreach status'};
    if (stage === 'follow_up') {
      const followUp = item.outreach?.follow_up || {};
      return followUp.awaiting_approval || followUp.draft_id
        ? {action: 'open', label: 'Review follow-up'}
        : {action: 'follow-up', label: 'Draft follow-up'};
    }
    if (stage === 'contact') {
      const hasCandidate = (item.contact_candidates || []).some((candidate) => candidate.contact_email);
      return hasCandidate
        ? {action: 'select-best-contact', label: 'Select best recipient'}
        : {action: 'automate', label: 'Find recipient'};
    }
    if (stage === 'research') return {action: 'research-contact', label: 'Verify recipient'};
    if (stage === 'sources') return {action: 'automate', label: 'Find second source'};
    const drafts = (item.drafts || []).filter((draft) => draft.status !== 'retired');
    if (drafts.length) return {action: 'open', label: 'Review pitch'};
    return hasTemplates
      ? {action: 'draft', label: 'Draft pitch'}
      : {action: 'open', label: 'Open pitch studio'};
  };

  const progressFor = (item) => {
    const stage = stageFor(item);
    const drafts = (item.drafts || []).filter((draft) => draft.status !== 'retired');
    const recipients = item.outreach_recipients || [];
    const outboxStatuses = [item.outreach?.outbox?.status, ...recipients.map((entry) => entry.outbox?.status)].filter(Boolean);
    const hasSent = outboxStatuses.includes('sent') || recipients.some((entry) => entry.outbox?.status === 'sent');
    const hasQueued = outboxStatuses.some((status) => ['pending', 'sending', 'retrying'].includes(status))
      || (drafts.some((draft) => Boolean(draft.outbox_id)) && !hasSent);
    const hasDraft = drafts.some((draft) => ['draft', 'approved'].includes(String(draft.status || '')) || draft.outbox_id) || hasQueued || hasSent;
    const hasApproved = drafts.some((draft) => draft.status === 'approved' || draft.outbox_id) || hasQueued || hasSent;
    const recipientDone = Boolean(item.contact_name && item.contact_email) && item.readiness?.needs_recipient !== true;
    const evidenceDone = item.readiness?.needs_independent_source !== true;
    const labels = {contact: 'Recipient', research: 'Verify recipient', sources: 'Evidence', pitch: hasDraft ? 'Review & approve' : 'Draft pitch', outreach: hasSent ? 'Sent' : 'Delivery', follow_up: 'Follow-up'};
    const summaries = {
      contact: 'Needs a verified recipient',
      research: 'Recipient needs verification',
      sources: 'Needs a second independent source',
      pitch: hasDraft ? (hasApproved ? 'Approved — ready to queue' : 'Draft ready for your review') : 'Ready to draft pitch',
      outreach: hasSent ? 'Sent — track replies and follow-ups' : 'Queued for delivery',
      follow_up: 'Sent — follow-up due',
    };
    const stageIndex = {contact: 0, research: 0, sources: 1, pitch: hasDraft ? 3 : 2, outreach: 4, follow_up: 4}[stage] ?? 0;
    const steps = [
      {key: 'recipient', label: 'Recipient', done: recipientDone},
      {key: 'evidence', label: 'Evidence', done: evidenceDone},
      {key: 'draft', label: 'Draft', done: hasDraft},
      {key: 'approval', label: 'Approval', done: hasApproved},
      {key: 'sent', label: 'Sent', done: hasSent},
    ].map((step, index) => ({...step, state: step.done ? 'done' : index === stageIndex ? 'current' : 'todo'}));
    return {
      stage,
      steps,
      currentStep: Math.min(steps.length, stageIndex + 1),
      totalSteps: steps.length,
      label: labels[stage] || 'Next step',
      summary: hasSent
        ? (stage === 'follow_up' ? 'Sent — follow-up due' : 'Sent — track replies and follow-ups')
        : (hasQueued ? 'Queued for delivery' : (summaries[stage] || '')),
      complete: steps.every((step) => step.done),
    };
  };

  const api = {stageFor, matchesFilters, nextStepFor, progressFor, sortProspects};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.PartnerWorkflow = api;
}(typeof window !== 'undefined' ? window : undefined));
