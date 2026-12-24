const test = require('node:test');
const assert = require('node:assert/strict');
const {stageFor, matchesFilters, nextStepFor, sortProspects, progressFor} = require('../src/guest_database_manager/static/partners-workflow.js');

const base = {
  organisation_name: 'Hope Press',
  partner_type: 'author_publisher',
  contact_name: '',
  contact_email: '',
  contact_research: [],
  readiness: {needs_independent_source: true},
};

test('every partner maps to exactly one actionable workflow stage', () => {
  assert.equal(stageFor(base), 'contact');
  assert.equal(stageFor({...base, contact_name: 'Ava'}), 'research');
  assert.equal(stageFor({...base, contact_name: 'Ava', contact_research: [{}]}), 'sources');
  assert.equal(stageFor({...base, contact_name: 'Ava', contact_research: [{}], readiness: {needs_independent_source: false}}), 'pitch');
});

test('choosing a recipient advances the same record instead of losing it', () => {
  const selected = {...base, contact_name: 'Ava Stone', contact_email: 'ava@hope.example'};
  assert.equal(stageFor(selected), 'research');
  assert.equal(matchesFilters(selected, '', 'all'), true);
  assert.equal(matchesFilters(selected, 'Ava Stone', 'all'), true);
  assert.equal(matchesFilters(selected, '', 'contact'), false);
});

test('search is case-insensitive and combines safely with stage filters', () => {
  assert.equal(matchesFilters(base, 'HOPE', 'contact'), true);
  assert.equal(matchesFilters(base, 'publisher', 'contact'), true);
  assert.equal(matchesFilters(base, 'missing', 'contact'), false);
  assert.equal(matchesFilters(base, 'hope', 'pitch'), false);
});


test('next best action matches the stage and never skips approval', () => {
  const contact = {...base};
  assert.deepEqual(nextStepFor(contact), {action: 'automate', label: 'Find recipient'});
  assert.deepEqual(
    nextStepFor({...contact, contact_candidates: [{contact_email: 'ava@hope.example'}]}),
    {action: 'select-best-contact', label: 'Select best recipient'},
  );
  assert.deepEqual(
    nextStepFor({...base, contact_name: 'Ava'}),
    {action: 'research-contact', label: 'Verify recipient'},
  );
  assert.deepEqual(
    nextStepFor({...base, contact_name: 'Ava', contact_research: [{}]}),
    {action: 'automate', label: 'Find second source'},
  );
  assert.deepEqual(
    nextStepFor({...base, contact_name: 'Ava', contact_research: [{}], readiness: {needs_independent_source: false}}, {hasTemplates: true}),
    {action: 'draft', label: 'Draft pitch'},
  );
  assert.deepEqual(
    nextStepFor({...base, contact_name: 'Ava', contact_research: [{}], readiness: {needs_independent_source: false}, drafts: [{status: 'draft'}]}, {hasTemplates: true}),
    {action: 'open', label: 'Review pitch'},
  );
});

test('advanced filters combine partner type, recipient state, and searchable candidates', () => {
  const prospect = {
    ...base,
    partner_type: 'wellbeing',
    contact_candidates: [{contact_name: 'Jordan Lee', contact_email: 'jordan@hope.example', role_title: 'Programme Director'}],
  };
  assert.equal(matchesFilters(prospect, '', 'all', {partner_type: 'wellbeing'}), true);
  assert.equal(matchesFilters(prospect, '', 'all', {partner_type: 'charity'}), false);
  assert.equal(matchesFilters(prospect, '', 'all', {recipient: 'has_candidates'}), true);
  assert.equal(matchesFilters(prospect, '', 'all', {recipient: 'needs_recipient'}), true);
  assert.equal(matchesFilters(prospect, 'jordan', 'all'), true);
  assert.equal(matchesFilters({...prospect, contact_name: 'Ava'}, '', 'all', {recipient: 'has_recipient'}), true);
  assert.equal(matchesFilters(prospect, '', 'all', {recipient: 'has_recipient'}), false);
});

test('role-inbox fallback skips personal research but still needs independent evidence', () => {
  const fallback = {
    ...base,
    contact_name: 'Partnerships team',
    contact_email: 'partnerships@hope.example',
    recipient_kind: 'role_inbox',
    recommendation: {recommended: false, recipient_kind: 'role_inbox', role_inbox_fallback: false, has_recipient: true},
    readiness: {needs_recipient: true, needs_contact_research: false, role_inbox_fallback: false, needs_independent_source: true},
  };
  assert.equal(stageFor(fallback), 'contact');
  const eligible = {
    ...fallback,
    fit_score: 82,
    recommendation: {recommended: false, recipient_kind: 'role_inbox', role_inbox_fallback: true, has_recipient: true},
    readiness: {needs_recipient: false, needs_contact_research: false, role_inbox_fallback: true, needs_independent_source: true},
  };
  assert.equal(stageFor(eligible), 'sources');
  assert.equal(stageFor({...eligible, readiness: {...eligible.readiness, needs_independent_source: false}}), 'pitch');
});

test('recommended and recipient-quality filters exclude partners without verified recipients', () => {
  const recommended = {
    ...base,
    contact_name: 'Ava Stone',
    contact_email: 'ava@hope.example',
    recommendation: {recommended: true, recipient_kind: 'named_person', has_recipient: true, role_inbox_fallback: false},
  };
  const fallback = {
    ...base,
    contact_name: 'Partnerships team',
    contact_email: 'partnerships@hope.example',
    recommendation: {recommended: true, recipient_kind: 'role_inbox', has_recipient: true, role_inbox_fallback: true},
  };
  assert.equal(matchesFilters(recommended, '', 'recommended'), true);
  assert.equal(matchesFilters(base, '', 'recommended'), false);
  assert.equal(matchesFilters(recommended, '', 'all', {recipient: 'recommended'}), true);
  assert.equal(matchesFilters(recommended, '', 'all', {recipient: 'named_recipient'}), true);
  assert.equal(matchesFilters(fallback, '', 'all', {recipient: 'named_recipient'}), false);
  assert.equal(matchesFilters(fallback, '', 'all', {recipient: 'role_inbox_fallback'}), true);
  assert.equal(matchesFilters(base, '', 'all', {recipient: 'recommended'}), false);
});

test('sortProspects prioritizes recommendation priority without breaking fit ordering', () => {
  const items = [
    {id: 1, organisation_name: 'Flagship', partner_type: 'public_figure', fit_score: 82, updated_at: '2026-12-01', recommendation: {priority_score: 94}},
    {id: 2, organisation_name: 'Needs recipient', partner_type: 'wellbeing', fit_score: 91, updated_at: '2026-12-03', recommendation: {priority_score: 91}},
  ];
  assert.deepEqual(sortProspects(items, 'priority').map((item) => item.id), [1, 2]);
  assert.deepEqual(sortProspects(items, 'fit').map((item) => item.id), [2, 1]);
});

test('sortProspects orders by fit, recency, name, confidence, and next step', () => {
  const items = [
    {id: 1, organisation_name: 'Zeta', partner_type: 'other', fit_score: 72, confidence: 'high', updated_at: '2026-12-01', contact_name: 'Ava', contact_research: [{}], readiness: {needs_independent_source: false}},
    {id: 2, organisation_name: 'Alpha', partner_type: 'wellbeing', fit_score: 88, confidence: 'low', updated_at: '2026-12-03', contact_name: ''},
    {id: 3, organisation_name: 'Mid', partner_type: 'charity', fit_score: 88, confidence: 'medium', updated_at: '2026-12-02', contact_name: 'Ben'},
  ];
  assert.deepEqual(sortProspects(items, 'fit').map((item) => item.id), [2, 3, 1]);
  assert.deepEqual(sortProspects(items, 'recent').map((item) => item.id), [2, 3, 1]);
  assert.deepEqual(sortProspects(items, 'name').map((item) => item.id), [2, 3, 1]);
  assert.deepEqual(sortProspects(items, 'confidence').map((item) => item.id), [1, 3, 2]);
  assert.deepEqual(sortProspects(items, 'stage').map((item) => item.id), [2, 3, 1]);
  assert.deepEqual(sortProspects(items, 'fit_asc').map((item) => item.id), [1, 3, 2]);
});

test('approved outreach leaves the active pitch workflow for the Sent / Outreach stage', () => {
  const outreach = {
    ...base,
    contact_name: 'Ava Stone',
    contact_research: [{}],
    readiness: {needs_independent_source: false},
    status: 'approved',
    outreach: {is_outreach: true, status: 'approved', outbox: {status: 'sent'}},
  };
  assert.equal(stageFor(outreach), 'outreach');
  assert.equal(matchesFilters(outreach, '', 'outreach'), true);
  assert.equal(matchesFilters(outreach, '', 'pitch'), false);
  assert.deepEqual(nextStepFor(outreach), {action: 'open', label: 'Outreach status'});
  const sorted = sortProspects([
    {...outreach, id: 1, fit_score: 99},
    {...base, id: 2, contact_name: '', fit_score: 95},
  ], 'stage');
  assert.deepEqual(sorted.map((item) => item.id), [2, 1]);
});

test('sent pitches without a reply move to the follow-up stage until followed up', () => {
  const sent = {
    ...base,
    contact_name: 'Ava',
    contact_research: [{}],
    readiness: {needs_independent_source: false},
    outreach: {is_outreach: true, follow_up: {due: false, eligible: false, awaiting_approval: false}},
  };
  assert.equal(stageFor(sent), 'outreach');
  assert.deepEqual(nextStepFor(sent), {action: 'open', label: 'Outreach status'});

  const due = {...sent, outreach: {is_outreach: true, follow_up: {due: true, eligible: true, awaiting_approval: false}}};
  assert.equal(stageFor(due), 'follow_up');
  assert.equal(matchesFilters(due, '', 'follow_up'), true);
  assert.equal(matchesFilters(due, '', 'outreach'), false);
  assert.deepEqual(nextStepFor(due), {action: 'follow-up', label: 'Draft follow-up'});

  const awaiting = {...sent, outreach: {is_outreach: true, follow_up: {due: true, awaiting_approval: true, draft_id: 12}}};
  assert.equal(stageFor(awaiting), 'follow_up');
  assert.deepEqual(nextStepFor(awaiting), {action: 'open', label: 'Review follow-up'});

  const followedUp = {...sent, outreach: {is_outreach: true, follow_up: {due: false, has_follow_up: true}}};
  assert.equal(stageFor(followedUp), 'outreach');
  assert.equal(matchesFilters(followedUp, '', 'follow_up'), false);
});


test('unfinished drafts for another recipient stay actionable after one recipient is sent', () => {
  const multi = {
    ...base,
    contact_name: 'Ava Stone',
    contact_email: 'ava.stone@hope.example',
    contact_research: [{}],
    readiness: {needs_independent_source: false},
    outreach: {is_outreach: true, follow_up: {due: false}},
    drafts: [
      {id: 1, status: 'approved', outbox_id: 10, recipient_email: 'ava.stone@hope.example'},
      {id: 2, status: 'draft', outbox_id: null, recipient_email: 'noah.reed@hope.example'},
    ],
  };
  assert.equal(stageFor(multi), 'pitch');
  assert.deepEqual(nextStepFor(multi, {hasTemplates: true}), {action: 'open', label: 'Review pitch'});
  assert.equal(stageFor({...multi, drafts: [
    {id: 1, status: 'approved', outbox_id: 10},
    {id: 3, status: 'draft', outbox_id: null, follow_up_of_draft_id: 1},
  ]}), 'outreach');
});


test('progressFor reports a clear current step and summary for every stage', () => {
  const ready = {...base, contact_name: 'Ava Stone', contact_email: 'ava@hope.example', contact_research: [{}], readiness: {needs_independent_source: false}};
  const draft = progressFor({...ready, drafts: [{id: 1, status: 'draft', body: 'Hello Ava'}]});
  assert.equal(draft.currentStep, 4);
  assert.equal(draft.totalSteps, 5);
  assert.equal(draft.summary, 'Draft ready for your review');
  const approved = progressFor({...ready, drafts: [{id: 1, status: 'approved', outbox_id: 99}]});
  assert.equal(approved.summary, 'Queued for delivery');
  const sent = progressFor({...ready, outreach: {is_outreach: true, outbox: {status: 'sent'}, follow_up: {due: false}}, drafts: [{id: 1, status: 'approved', outbox_id: 99}]});
  assert.equal(sent.summary, 'Sent — track replies and follow-ups');
  assert.equal(sent.currentStep, 5);
  assert.equal(progressFor({...base, contact_name: '', contact_email: '', readiness: {needs_recipient: true, needs_independent_source: true}}).summary, 'Needs a verified recipient');
});
