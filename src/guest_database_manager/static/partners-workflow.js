(function exposePartnerWorkflow(root) {
  const stageFor = (item) => {
    if (!item.contact_name) return 'contact';
    if (!(item.contact_research || []).length) return 'research';
    if (item.readiness?.needs_independent_source) return 'sources';
    return 'pitch';
  };

  const matchesFilters = (item, query = '', stage = 'all', filters = {}) => {
    const normalizedQuery = String(query).trim().toLowerCase();
    const partnerType = String(filters.partner_type || '').trim().toLowerCase();
    const recipient = String(filters.recipient || '').trim().toLowerCase();
    const candidates = (item.contact_candidates || []).filter((candidate) => candidate && candidate.contact_email);
    const hasRecipient = Boolean(String(item.contact_name || '').trim());
    const searchable = [
      item.organisation_name,
      item.partner_type,
      item.contact_name,
      item.contact_email,
      item.research_summary,
      item.website,
      ...candidates.flatMap((candidate) => [candidate.contact_name, candidate.contact_email, candidate.role_title]),
    ].map((value) => String(value || '').toLowerCase()).join(' ');
    if (partnerType && String(item.partner_type || '').toLowerCase() !== partnerType) return false;
    if (recipient === 'has_recipient' && !hasRecipient) return false;
    if (recipient === 'needs_recipient' && hasRecipient) return false;
    if (recipient === 'has_candidates' && !candidates.length) return false;
    if (recipient === 'needs_candidates' && candidates.length) return false;
    return (!normalizedQuery || searchable.includes(normalizedQuery))
      && (stage === 'all' || stageFor(item) === stage);
  };

  const sortProspects = (items, sort = 'fit') => {
    const confidenceRank = {high: 3, medium: 2, low: 1};
    const stageRank = {contact: 0, research: 1, sources: 2, pitch: 3};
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
    return list.sort((a, b) => fit(b) - fit(a) || updated(b).localeCompare(updated(a)) || id(b) - id(a));
  };

  const nextStepFor = (item, {hasTemplates = false} = {}) => {
    const stage = stageFor(item);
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

  const api = {stageFor, matchesFilters, nextStepFor, sortProspects};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.PartnerWorkflow = api;
}(typeof window !== 'undefined' ? window : undefined));
