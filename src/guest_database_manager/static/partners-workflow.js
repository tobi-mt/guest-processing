(function exposePartnerWorkflow(root) {
  const stageFor = (item) => {
    if (!item.contact_name) return 'contact';
    if (!(item.contact_research || []).length) return 'research';
    if (item.readiness?.needs_independent_source) return 'sources';
    return 'pitch';
  };

  const matchesFilters = (item, query = '', stage = 'all') => {
    const normalizedQuery = String(query).trim().toLowerCase();
    const searchable = [
      item.organisation_name,
      item.partner_type,
      item.contact_name,
      item.contact_email,
    ].map((value) => String(value || '').toLowerCase()).join(' ');
    return (!normalizedQuery || searchable.includes(normalizedQuery))
      && (stage === 'all' || stageFor(item) === stage);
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

  const api = {stageFor, matchesFilters, nextStepFor};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.PartnerWorkflow = api;
}(typeof window !== 'undefined' ? window : undefined));
