# Mirror Talk Partner Intelligence — Production Checklist

This module is a separate, review-first workflow inside the authenticated Mirror Talk operations environment. It does not send messages, publish content, or contact a prospect automatically.

## Phase 0 — Product and governance foundation

- [x] Define the product boundary: research, ranking, drafting, review, and outcome capture.
- [x] Define the public-facing Mirror Talk collaboration value proposition and excluded partner categories.
- [x] Establish hard controls: source provenance, factual/inference separation, human approval, suppression, audit events, and no auto-send.
- [x] Define outcome metrics: review approval, evidence accuracy, time-to-draft, reply, meeting, booking, opt-out, and complaint rates.
- [ ] Obtain production owner approval for brand voice, excluded categories, retention period, and lawful-basis assessment for each outreach market.

## Phase 1 — Data foundation

- [x] Add dedicated prospect, evidence, draft, outreach, and suppression tables through a repeatable migration.
- [x] Provide transactional repository operations and immutable audit events.
- [ ] Ingest Mirror Talk episode metadata/transcript-derived themes without changing episode titles or provenance.
- [x] Build a prospect profile from approved manual/public-source inputs.

## Phase 2 — Research and recommendation intelligence

- [x] Require two independent public sources before a prospect can be pitch-ready.
- [x] Extract only attributable factual snippets and retain canonical source URLs.
- [x] Score fit transparently: mission, timeliness, editorial connection, mutual value, reachability, and safety.
- [x] Require reviewers to distinguish verified facts from suggested framing through source-linked evidence and editable drafts.
- [x] Block unsuitable categories and sensitive-data profiling.

## Phase 3 — Pitch drafting and review

- [x] Produce a source-backed, editable pitch draft; never fabricate metrics, relationships, or outcomes.
- [x] Create a review state machine: research → draft → approved / rejected / suppressed.
- [x] Enforce an explicit human approval before any export/handoff.
- [x] Version drafts, retain review reasons, and record every material change.

## Phase 4 — Operations and outcomes

- [x] Add an authenticated Partner Intelligence workspace and JSON API.
- [x] Permit manual CRM/email handoff only after approval; no sending capability in this module.
- [x] Capture replies, meetings, bookings, decline reasons, and opt-outs.
- [ ] Feed aggregate outcomes back into reports; do not silently retrain on sensitive data.

## Phase 5 — Quality and release readiness

- [x] Cover repository, validation, authorization, state transitions, XSS, and regression cases with tests.
- [ ] Rehearse migrations on empty/current/legacy database copies and verify backup/restore.
- [x] Run static checks and the full regression suite.
- [ ] Configure production secrets, retention job, monitoring, lawful-basis documentation, and named approvers before deployment.

## Non-code production gates

The implementation can be release-ready without contacting anyone. Production activation still requires the unchecked governance and deployment approvals above. These are deliberately human decisions and cannot be safely inferred or automated.

## Provider configuration

- `APOLLO_API_KEY` is server-side only and must never be exposed to browser code.
- Live Apollo People Search is disabled by default. Enable it with `APOLLO_LIVE_ENRICHMENT_ENABLED=true` only after the Apollo plan permits API People Search and a controlled live check succeeds.
- Apollo CSV import and public-source research remain available when live enrichment is disabled.
- Approving and queueing a pitch is an externally visible email action. Confirm the email provider, sender domain, approver roles, and test recipient before enabling production outreach.

## Free public-source enrichment

- First-party research checks the organisation host only, respects `robots.txt`, blocks private/local network destinations, and extracts published contacts plus JSON-LD person/role metadata without guessing emails.
- RSS/Atom feeds and sitemaps provide first-party publication and timing signals.
- Wikidata provides medium-confidence structured identity signals.
- OpenAlex checks institutions first, then broadens to relevant indexed works when no institution match exists.
- Crossref provides publication and publisher signals.
- GDELT provides low-confidence news discovery that always requires editorial review. If the document API is unavailable, it checks a bounded recent official GKG snapshot and reports zero matches honestly.
- ORCID uses first-party identifiers when present and otherwise performs a public affiliation search; affiliation results remain review-required.
- Each attempted provider records `completed` even when it truthfully returns zero matches; zero-match runs carry `no_results`. Network/provider errors remain `failed`, and one unavailable provider cannot block the others.

## Recommendation and recipient policy (2026-12-23)

- A partner is marked **Recommended** only when it has a verified recipient email, at least two independent public source domains, a fit score of 70+, and an active status (not suppressed, rejected, approved, contacted, responded, or booked).
- Named decision-makers are always preferred. Public-web research extracts a named person and role only when clearly tied to a published email or structured contact data; Apollo candidates are ranked the same way.
- A verified team/role inbox is a fallback only for a strong-fit prospect (fit 75+). Team-inbox fallback skips the named-person contact-research step, but still requires two independent sources and human pitch approval before outbox handoff.
- The transparent 100-point score covers mission alignment, editorial connection, timeliness, mutual/audience value, recipient accessibility, evidence quality, brand safety, and partner type. Fit scoring uses only primary, human-readable evidence (`manual`, `public_web`, `first_party`/JSON-LD, and media feeds) and excludes noisy automated research matches such as fuzzy Crossref/OpenAlex/ORCID/GDELT hits and script-boilerplate scrapes. Flagship reach requires explicit high-reach signals (bestsellers, major media, awards, celebrity/public-figure type, etc.) and receives a transparent tier boost without lowering the evidence or recipient bar.
- `POST /api/partners/rescore` (admin/CSRF-protected) previews (`dry_run: true`) or applies a deterministic rule-score refresh to existing prospects, records `prospect_rescored` audit events, and leaves drafts/outreach approvals untouched. Recommended partners must also have a non-`other` partner type and pass mission/editorial/evidence component gates.
- New partner types `public_figure` and `brand` carry tailored decision-maker role suggestions and lookalike discovery prompts, and the pitch studio includes a dedicated `flagship_conversation` objective for high-profile guests. The lookalike brief includes a permanent breakthrough-reach stretch goal, while every surfaced segment remains a research prompt until sources and a recipient are verified.
- The Partner Intelligence workspace surfaces a Recommended-now panel, a Recommended stage filter, named-recipient and team-inbox fallback filters, and visible reasons/status on every card. The bounded autopilot also drafts eligible prospects already at the ready-to-pitch stage and never approves or sends.
