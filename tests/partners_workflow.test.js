const test = require('node:test');
const assert = require('node:assert/strict');
const {stageFor, matchesFilters, nextStepFor, sortProspects} = require('../src/guest_database_manager/static/partners-workflow.js');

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
