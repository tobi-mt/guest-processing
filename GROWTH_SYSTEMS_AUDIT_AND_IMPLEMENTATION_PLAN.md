# Growth Closed-Loop Systems: Audit and Implementation Plan

- **Audit date:** 30 December 2026
- **Code audited:** `19c501f` on `codex/project-analysis-cleanup`
- **Mode:** read-only static audit, plus the existing automated suite. No production data, production dashboards, provider accounts, or outbound messages were accessed or changed.
- **Local verification:** `pytest -q` → **1,267 passed in 296.40s** at audit time. The suite was green but did not cover the defects below. The tracked `guest_database.db` is at schema migration 47 while the code is at migration 83, so it was not used as evidence about production state.

### Implementation progress (Phase 1 safety foundation)

Completed and regression-tested in the first implementation pass:

- F-00: public intake no longer returns serialized guests, no longer matches existing guests by name, no longer clears acceptance on re-application, and agency referrals no longer attach representative CC contacts or put PII in intake URLs.
- F-01: added first-class `closed_periods` (migration 84), server-side closure/blackout checks for regular and operator-proposed slots, booking/reschedule conflict checks with duration + buffer, reschedule token expiry/status gate, body cap, public write rate limits, availability UI for closures, booking-page closure notice.
- F-02: growth dashboard resolves latest periods per KPI metric and excludes public rating observations from KPI recency.
- F-03: reach learning reads canonical latest revisions only, avoids dimensional/non-additive/overlap inflation, and uses idempotent dedupe keys.
- F-04: Google token errors distinguish `invalid_grant` from transient failures; one failing channel no longer blocks other channels.
- F-05/F-06 (partial): real social metrics writer now records parsed experiment arms; timing arms use audience-local morning/evening windows; social funnel carries source platform through listen/signup events; newsletter no longer reverses an unsubscribe; public tracking secrets no longer use hard-coded values; `/listen` is indexable.
- F-10/F-11 (partial): partner source independence uses registrable domains; flagship is evidence-backed rather than type-based; discovery preserves charity; partner tracking fails closed in production; send-time suppression checks and opt-out/bounce cancellation of queued partner mail.
- F-08/F-12 (partial): advisory excludes unmeasured/censored episodes and fixes provider/geography ranking; planning AI GET is read-only and never persists research; invalid guest transitions are rejected before legacy writes; cross-workspace cache invalidation is unified; release email requires `released`; default RSS/transcript automation is now opt-in.
- F-06/F-09 (follow-up pass): LinkedIn direct post metrics and Buffer post metrics are wired into `SocialEngagementCollector`; posts with provider ids but empty permalinks are eligible; Reach now puts guest reach, episode table, post engagement and platform history behind a progressive-disclosure Explore panel.

Still open from the roadmap: the full unified experiment registry and per-platform D7/D28 learning, X direct measurement where Bundle is unavailable, full double opt-in, partner evidence-verification workflow and outcome-loop redesign, complete guest lifecycle/read-model unification, alert routing/worker leases, Executive Reach Brief primary-view redesign, and broader UX modernization across every page. The plan below remains the implementation source of truth for those phases.

---

## 1. Executive assessment

The system has an unusually strong administrative foundation: lifecycle transitions, optimistic concurrency, audit events, an outbox, migrations, RSS reconciliation, provenance-aware podcast analytics, and governance-heavy partner and recommendation workflows. The problem is not a lack of features. It is that **the growth loops are not reliably closed**:

1. **The evidence layer can be wrong.** The canonical growth dashboard can be zeroed by daily Apple ratings sync, the podcast-reach learning loop sums revisions, overlapping windows, dimensions and non-additive metrics, and public rating observations determine the "latest period" for unrelated KPIs.
2. **The sensors lose the signal they are supposed to learn from.** Social landing pages discard the source platform, Buffer/LinkedIn/X posts are not measured, the experiment writer omits the arm fields the learner reads, and content scores are taken once, only six hours after posting.
3. **The decisions are not consistently connected to actions.** Only a few loops change anything; several only append signals. There is no single experiment registry, no reliable exposure/holdout record, no universal revert path, and the most important recommendation surfaces disagree or overwhelm.
4. **Safety gaps exist at the edges.** A public intake submission can match an existing guest by name, overwrite the record and return private fields including the booking token; an agency referral can attach an arbitrary CC recipient to a guest's future emails (F-00). Guests can book during closed periods through reschedule/override paths (F-01). Booking body size, public endpoints and newsletter consent lack basic controls, and partner tracking secrets fall back to a hard-coded value.
5. **Workflow state is not single-source-of-truth.** Guest decisions split across legacy fields and `guest_applications`; some updates are non-atomic and optimistic locking is optional; a page-load GET performs web research and writes guest records (F-12).
6. **The UI is strongest where the workflow is narrow and weakest where the data is broad.** Partner and guest workspaces are comparatively focused; Podcast Reach presents roughly twenty panels and four or five competing "what to do" surfaces. It is informative but not decision-grade.

**Recommendation:** do not add more autonomy first. Spend the first two weeks fixing availability safety and evidence correctness, then add a real experiment/decision layer, then simplify Reach and close the social/SEO, partner and guest workflow loops. The plan below targets **100% closed-loop coverage** (every loop has a sensor, definition, evidence snapshot, decision rule, action, outcome, guardrail, owner and rollback) and **20–50% relative gains in conversion quality** within two quarters, with exact targets calibrated from a Week-1 baseline rather than guessed.

---

## 2. Scope and method

Audited areas:

- Guest intake, booking, availability, reschedule, action queue, operations and planning workflows
- Growth loops, growth intelligence dashboard, recommendation/experiment plumbing
- Social Studio, content amplification, publish workers, post engagement, funnel/attribution, newsletter growth
- Podcast Reach: connectors, registry, source monitor, analytics dashboard, advisory and forecasts
- Partner Intelligence: discovery, enrichment, scoring, evidence, drafting, outreach, replies, suppressions, tracking
- Cross-cutting: authorization, public endpoints, secrets, alerting, background workers, migrations, test coverage

Method: route-to-database-to-UI tracing on the real call paths, review of recent schemas and migrations, review of regression tests against production writers, and one full local test run. Findings labelled **confirmed** are directly visible in code. Where the effect depends on production data or external provider behaviour, that is stated explicitly.

---

## 3. Current capability map

| Domain | What already works well | What is missing or fragile |
| --- | --- | --- |
| Guest lifecycle | Versioned migrations, audit events, lifecycle transitions, outbox, RSS reconciliation, duplicate/identity review | Public intake identity takeover/CC injection; legacy and application states disagree; optimistic concurrency optional; some reads write; booking calendar policy is not a domain object; action queue has dead ends |
| Podcast Reach evidence | Source separation, revision chain, overlap groups, D7/D28-style provenance, platform registry, local collectors, source freshness fields | Some aggregations are wrong; connectors misclassify failures; advisory and growth dashboard treat unmeasured/censored data as real zeros or latest periods |
| Social Studio / amplification | Multiple publishers, durable post rows, retry/reliability helpers, artwork, copy generation, timing models | Source attribution is lost at landing; LinkedIn/X/Buffer posts are unmeasured; scores are age/platform-biased and frozen; autopublish packs spray all channels; SEO landing is `noindex` |
| Growth loops | One signal/decision/run schema, pause controls, loop health UI, recency weighting, a slot model, shadow-learning pattern in recommendations | Most loops are write-only; reach inputs are invalid; writer/reader schema mismatch; no real experiment assignment/holdout; no revert operation |
| Partner Intelligence | Strong provenance, source-linked drafts, approvals, suppressions, outcomes, replies, onboarding, anti-spam controls | Domain independence is bypassable; auto-flagship bias; evidence verification is not actionable; send-time suppression and outcome state are unsafe; tracking secret fallback |
| Guest workflows | Three-step intake, accessible forms, saved local draft, canonical state projection, readiness gates | Personal data in prefill URLs; no returning-applicant/status loop; no cross-device resume; performance/learning does not feed planning |

---

## 4. Confirmed findings and required fixes

### F-00 (Critical) — Public intake can overwrite an existing guest, leak private fields, and inject a CC recipient

**Evidence**

- The public `/api/intake` response returns the full serialized guest (`web_interface.py:15977-15996`). No session is required: when no API token is configured the request is open, and even with a token configured the fallback only checks caller-supplied `Origin`/`Referer` headers (`_is_authorized_request`/`_is_trusted_public_intake_request` at `17426-17460`), which are not authentication. `serialize_guest` copies every database column, including `booking_token`, research, provenance and original data (`web_interface.py:909-934`), and `create_guest` returns that object (`7855-7863`).
- `_email_used_by_other_guest` only rejects an email already used by a *different name* (`web_interface.py:7865-7877`). A submission with a fresh email but an existing guest's name passes; `upsert_guest` then finds the existing record by name alone (`database.py:848-884`), overwrites profile fields in place, keeps the existing email (`database.py:896-905`), and returns the existing record — including its booking token — to the public caller. Anyone who knows or can guess a past guest's name can read private fields and overwrite that guest's data without authentication.
- The `on_behalf` / agency path (`web_interface.py:7910-7967`) bypasses the intake validation that only runs for `INTAKE_SOURCE_NAME` (`798-822`), accepts any supplied guest email, and calls `upsert_guest_communication_contact` for the agency email with defaults `role="representative"`, `cc_policy="all_guest_emails"` (`database.py:452-485`). `_representative_cc_recipients` then CCs every active representative on all guest-facing emails (`web_interface.py:8073-8088`). Someone who knows a guest's email can attach themselves as a CC recipient on that guest's approval, booking, reminder and release emails.
- A returning accepted guest who re-submits intake hits the `is_new_intake` branch in `upsert_guest`, which resets `is_processed`, `email_status`, `email_sent_at` and `skip_reason` to their undecided values (`database.py:932-941`). Booking eligibility requires `email_status == "accepted"` (`web_interface.py:8710-8721`), so the guest silently loses their booking link and, if they already have an interview or episode, is also excluded from the review queue (`web_interface.py:5352-5368`).
- `/api/intake` has no rate limiter or human-verification challenge; the only limiter in the app is for login/recovery.

**Impact:** unauthenticated data exposure and record tampering, email-recipient injection (privacy/security and deliverability risk), and a returning-guest experience that breaks the primary conversion path. This is a stop-ship issue independent of growth analytics.

**Required change**

- Public intake returns only a receipt id/message — never a serialized guest or booking token. Never match an unauthenticated submission to an existing identity by name alone. Existing-identity updates require an emailed magic link or an authenticated operator action; new submissions from a known email create an application and notify/request verification rather than silently rewriting the guest.
- Agency referrals require verification before attaching any representative or CC policy. Never let an unauthenticated referral add a CC recipient to future guest emails. Apply the same spam/abuse validation, rate limiting and human verification to agency referrals and normal intake.
- Re-applications must append an application without clearing the prior accepted decision or invalidating an existing booking link; surface a returning-applicant status page instead.
- Add security regression tests: fresh-email/same-name submission cannot read or overwrite an existing record; referral cannot add a CC; accepted guest re-application keeps booking eligibility; response contains no private fields.

**Acceptance:** a public caller can never retrieve or mutate an existing guest by name; no unverified representative is CC'd; returning accepted guests retain booking access; all three cases have failing-before tests.

---

### F-01 (Critical) — Guests can still book on closed dates; conflict protection is path-dependent

**Evidence**

- A public booking token is accepted if the guest's email status is `accepted`; there is no calendar-policy check at that boundary (`web_interface.py:8710-8721`).
- Regular slots skip manually saved `blackouts` (`web_interface.py:9241-9245`). However, explicit reschedule-proposal options are appended afterward and only check "future and not busy" — they bypass `blackouts`, weekday limits, booking window, and the regular schedule (`web_interface.py:9291-9318`).
- There is no first-class "podcast break" / season closure object. A Google all-day event is detected as "Away" only by a browser-side regex on titles such as "podcast break" (`availability.js:97-114, 150-152`). Server-side it only happens to block because all-day events become 24-hour busy windows.
- The "podcast break" / manual blackout state shown in the Availability calendar is not the same rule set used by the public booking page.
- Public reschedule conflicts: the database conflict query runs only when the incoming `source` is exactly `public_booking`, and compares only exact equality of `scheduled_for` (`database.py:1418-1427`). Rescheduling an operator-created interview through the public reschedule token does not run that check, and neither path checks overlap or the configured conflict buffer at write time.
- Reschedule tokens never expire and are not gated by interview status (`_interview_from_reschedule_token` at `web_interface.py:8723-8733`; `reschedule_token_created_at` is stored but never checked). A cancelled interview can be reopened through an old reschedule link because `cancelled -> scheduled` is an allowed lifecycle transition.
- Booking slots are labelled only in the host/booking timezone; the guest's browser timezone is captured only at submit (`booking.js:93-124, 289-300, 447-451, 469-471`). If Google Calendar listing fails, the whole public booking page is rejected and falls back to a generic invitation screen (`web_interface.py:9139-9148`, `booking.js:481-483`).
- `/api/booking/confirm` reads JSON without any size cap (`web_interface.py:15999-16005`, `_read_json_payload` at `16902-16915`).

**Impact:** bookings during breaks, double bookings, calendar collisions within the buffer, and guest/operator loss of trust. This is the clearest revenue- and trust-damaging defect.

**Required change**

- One server-side **Availability Policy Engine** used by: public slot listing, public confirm, reschedule listing, reschedule confirm, proposal creation, operator slot suggestions, and calendar UI. It returns allowed slots plus explicit reason codes (`break`, `blackout`, `weekday`, `notice`, `window`, `busy`, `buffer`, `capacity`).
- A first-class `booking_closed_periods` table with start/end date, timezone, reason, whether new bookings and/or reschedules are blocked, creator and audit fields. Individual `blackouts` and Google all-day events become inputs to the same evaluator, not separate ad hoc rules.
- When a break is active: new booking links are paused or show "We are on a production break; booking reopens on X" with a notify/waitlist option. Existing bookings inside a newly declared break are surfaced as an operator reschedule queue, never silently cancelled.
- Confirm every booking/reschedule inside `BEGIN IMMEDIATE` by re-running the evaluator, then checking overlap with buffer against all non-cancelled interviews except the record being rescheduled. Do not rely on exact-start equality.
- Apply a body-size limit, rate limit, and idempotency token to public booking endpoints. Add regression tests covering every path, DST boundaries, multi-day breaks, proposal options inside a break, and concurrent requests.

**Acceptance:** zero bookings on closed dates across all paths; zero overlaps including buffer; no public path accepts a slot the evaluator did not return; tests exercise UI/API parity.

---

### F-02 (Critical) — Daily Apple ratings sync zeroes the Growth Intelligence dashboard

**Evidence:** `GrowthIntelligence.dashboard()` selects all rows from `current_growth_metric_observations`, then defines `latest_period` as the maximum `period_end` across every provider and metric, and filters all KPIs to rows matching that date (`growth_intelligence.py:928-957`). Apple public ratings are written daily with `period_start = period_end = today` and provider `apple_podcasts_public` (`public_ratings.py:17, 249-267`). Whenever ratings are the newest observation (and no business KPI was written that same day), `reach`, `discovery`, `distribution` and `owned_audience` become `0`/`None`, because only rating rows match `latest_period`; `freshness` still reports `current` because "today" exists for an unrelated metric. Even when other rows share the date, unrelated grains are mixed into the same "current" slice.

**Impact:** the growth overview is silently wrong on rating-sync days; decisions and exported summaries can be based on zeros while appearing current.

**Required change:** compute latest period and freshness **per metric family** (and per grain/scope), explicitly exclude `source_class='public_listing'` from business KPI recency, and test with rating rows newer than all other observations. Never let one provider's cadence determine another metric's "current" period.

**Acceptance:** adding a same-day rating observation leaves every prior KPI unchanged; freshness is reported per family; test fails on the current implementation.

---

### F-03 (Critical) — The podcast-reach learning loop feeds on mathematically invalid evidence

**Evidence:** `_run_reach` runs `SUM(metric_value)` over the raw `growth_metric_observations` table for 30 days, grouped by provider and metric (`growth_loops.py:685-699`). That table is an append-only revision history. The query ignores:

- superseded revisions (the canonical read is `current_growth_metric_observations`);
- overlap groups and source authority;
- show vs episode grain;
- dimensional breakdowns (country, device, app, age, gender);
- traffic scope (`organic`, `paid`, `all`);
- non-additive metrics (unique listeners, percentages, ratings);
- overlapping periods (e.g. daily and monthly rows for the same series, 7/28/90-day windows, lifetime snapshots);
- the fact that newsletter learning writes cumulative all-time metrics as 30-day observations (`newsletter.py:1658-1698`).

Each run inserts fresh rows into `growth_signals` with no idempotency or unique key (`schema_manager.py:2244-2258`). `run_if_due` has no lease, so replicas can run the same cycle concurrently (`growth_loops.py:176-187`). An error branch still stamps `last_run_at`, delaying retry for six hours (`growth_loops.py:210-223`).

**Impact:** "reach signals" can be inflated by revisions, repeated cumulative snapshots, overlapping windows and non-additive counts. They are currently mostly inert, but they are presented as learning and would poison any future automation.

**Required change**

- Delete the raw-table aggregation from learning. Add a versioned evidence query layer that returns **one canonical fact per metric/window/grain** from the current view, with definitions for overlap authority and additivity.
- Learning runs read an immutable `growth_loop_evidence_snapshots` record (query version, filters, hash, payload, freshness, quality status). A decision must reference the snapshot it used.
- Add a database-backed lease, cycle idempotency key, error backoff, and per-loop run outcome. Move pause/status changes and re-runs behind audit.
- Drop newsletter cumulative-rate metrics from summable signals; store windowed deltas or latest-value metrics with explicit semantics.
- Add a property/integration test using the real writers: daily rows + monthly rows + superseded revisions + show/episode rows + country rows → exactly the expected canonical totals.

**Acceptance:** no loop can query unversioned raw observations; repeated cycles produce zero duplicate signals; rebuilds are idempotent; snapshot hashes are stable.

---

### F-04 (High) — Google connector failures are misclassified and one channel blocks the rest

**Evidence**

- `_post_form` collapses every `HTTPError`, network error and timeout into one error (`podcast_analytics_connectors.py:1483-1491`). `_refresh_access_token` converts every such error into "Google authorization was revoked or expired" (`1443-1454`). `_sync_google_connection` marks the connection `revoked` whenever the message contains "authorization" (`1027-1030`), and subsequent runs return `reconnect_required` forever (`987-988`).
- `sync_google` processes connections with a list comprehension (`952`). Any exception aborts the list, so failures on one channel prevent all later channels from syncing.

**Impact:** a transient outage, timeout or temporarily missing OAuth configuration permanently disables a channel until manual re-consent, and one bad channel blocks the healthy ones. This directly causes the "missing/partial" reach data that then biases the dashboard and advisory.

**Required change:** classify only real `invalid_grant`/401 token rejections as `revoked`; use retryable `provider_sync_failed` with backoff for 429/5xx/network/config errors. Isolate each connection with per-channel try/except, return an aggregate `partial` status, and emit an audit event for every failed channel. Add tests for 500/timeout vs invalid_grant and multi-channel partial failure.

**Acceptance:** transient failures never produce `revoked`; a failing channel does not prevent other channels from completing; status is visibly `degraded/partial` without manual intervention.

---

### F-05 (High) — "Self-learning" is mostly not wired from the real writer to the real action

**Evidence**

- The real social metrics writer stores `experiment_arm` plus a single `style` string, but the learner reads separate `meta.copy_arm`, `meta.art_arm` and `meta.timing_arm` keys (`web_interface.py:2880-2884` vs `growth_loops.py:397-413`). The unit tests pass because they hand-seed those keys (`tests/test_growth_loops.py:199-247`). Real clip posts therefore never produce the experiment cells the learner queries.
- The `style` value is the composite `copy:…|art:…|timing:…|cta:…` string, so "style preference" groups by the full arm tuple, not copy style.
- `copy_arm` does not change caption text; draft captions are built only from CTA variants (`content_amplification.py:2457-2473, 3131-3144`). It is an artwork-copy lever, not a caption-copy lever.
- Timing arms are mislabelled: the "morning" amplification arm is 13:00 UTC = 14:00/15:00 Europe/Berlin, and "evening" is "now + 5 minutes" (`content_amplification.py:1690-1697`); the timing experiment defaults off (`1346-1350`). Amplification does not use the learned `social_time_slots` model at all.
- Two writers overwrite `social_time_slots` with different semantics: `growth_loops._run_social_timing` upserts recency-weighted sums, then `scheduling_intelligence.rebuild_slot_model` deletes/rebuilds from clip posts and click-only observations (`scheduling_intelligence.py:411-432`; triggered at `web_interface.py:2889-2890`). An amplification post with both clicks and engagement is counted twice in the loop.
- `_run_recommendations` and `_run_planning` only copy counts into `growth_signals`; nothing consumes them. `_run_amplification` writes `best_platform` / `underperforming_platform` into `growth_loops.settings_json`, but no production code reads those keys. This is write-only learning.
- `overview()` advertises `reversible: True`, but no revert operation exists; `growth_decisions.reverted_at` and `revert_reason` are never written.
- There are three separate experiment notions — `growth_experiments` (manual metadata), `growth_loops` arms, and `amplification_posts` CTA arms — with no shared assignment/exposure/evaluation record.

**Impact:** the system reports "growth loops" and "controlled tests" that cannot reliably learn or act; users lose trust in the concept and real optimization opportunities are missed.

**Required change**

- Make one **experiment registry** the source of truth: hypothesis, owner, unit of randomization, arms, primary metric, guardrails, window, minimum sample/power rule, start/end, decision, rollback, linked loop. Link loops to experiments rather than maintaining parallel state.
- Record assignment, exposure, maturity snapshot, and evaluation in append-only tables. Use one slot-model writer (or one canonical rebuild that includes all evidence, deduped by post). Remove or disable every loop that does not have an action consumer and a revert path.
- Fix the actual writer/learner contract and add a test that goes through `_refresh_social_metrics` (not hand-seeded JSON) into `_run_social_timing`. Either make `copy_arm` change captions and rename artwork arms, or rename the lever honestly.
- Add a manual "revert decision" action with audit and automatic expiry where applicable.

**Acceptance:** every active loop has an owner, a real producer, an evidence snapshot, an action binding, a measurable outcome, and a working revert; no dead or write-only loops remain enabled.

---

### F-06 (High) — Social/SEO attribution is structurally broken; promoted landing pages are excluded from search

**Evidence**

- **Source platform is discarded after landing.** The landing page records `landing_view` with `utm_source` (`web_interface.py:12755-12761`), but every post-landing link it renders uses `platform="landing"` (`social_funnel.py:396-416, 527-530`). Signups are recorded as `platform='email'` (`social_funnel.py:221-231`). The amplification loop computes per-platform listen/player/signup rates by grouping `funnel_events` by the social platform (`growth_loops.py:748-835`). Those rates are structurally `0.0` for real traffic; the platform-conversion decision cannot fire. Outbound links also forward `utm_source=landing` to the podcast host (`web_interface.py:12824-12836`). `tests/test_growth_automation.py:689` currently asserts this broken value.
- **The owned episode landing page is `noindex,follow` with a self-referential canonical** (`social_funnel.py:605-609`). All social/share-kit traffic lands there, so campaign links build no organic search equity.
- **Key B2B channels are unmeasured.** Direct post analytics covers only Bluesky, YouTube, Facebook, Instagram and Threads (`social_engagement.py:30-36, 189-238`). LinkedIn/X fall back to Bundle analytics, which the code itself notes is `plan_required` for this team (`224-226`); a LinkedIn direct collector is not wired despite `LinkedInPublisher.metrics()` existing (`social_providers.py:1500-1526`). Buffer posts get an empty permalink (`buffer_social.py:558-566`) and `_eligible_posts` requires a non-empty permalink (`social_engagement.py:243-257`), so X/TikTok/LinkedIn posts published via Buffer are invisible to learning. Buffer's post-metrics method exists (`buffer_social.py:382-430`) but is only used for clips.
- **Public attribution is forgeable.** `/go` and `/r/amplify` accept platform/campaign from the query string without signatures or rate limits (`web_interface.py:12786-12810, 12942-13004`); `mt_vid` is trusted as a client-supplied cookie (`17125-17144`); funnel hashing has a hard-coded fallback secret (`social_funnel.py:59-73`). Bot detection is user-agent regex only.
- **Email growth has a consent bug.** `/api/newsletter/subscribe` immediately writes `status='subscribed', consent_basis='explicit_opt_in'` with no confirmation email (`social_funnel.py:189-213`) and changes an existing `unsubscribed` address back to `subscribed`. No rate limit protects it.
- **Publication targeting is capability-blind.** Default allowed platforms include Pinterest/Tumblr; Bundle support is not checked in `bundle_platform_allowed` (`content_amplification.py:1303-1306, 1531-1549`), so unsupported destinations can be queued and fail terminally. Pack mode sends an episode to every allowed channel in one day and counts the pack as one "daily limit" unit (`1555-1740`), encouraging volume over channel fit.

**Impact:** post performance cannot be attributed to a channel, B2B channels never learn, search receives no equity from campaign pages, and "conversion" numbers can be polluted or misread.

**Required change**

- Introduce a signed, first-party **visit token** carrying source platform, campaign, post id, content arm and landing id through `/l → /r/amplify → /listen → /go → subscribe`; persist a `visitor_journey`/conversion link. Record the originating platform on every event and keep it through host UTMs.
- Decide the SEO architecture explicitly: either `noindex` landing pages that canonicalize to the owned WordPress episode page, or indexable pages with `PodcastEpisode` JSON-LD, complete Open Graph/Twitter data, sitemap inclusion and canonical URLs. Do not ship `noindex` with self-canonical.
- Add LinkedIn/X direct post metrics and Buffer post metrics; make Buffer posts eligible by provider id. Track metric coverage per channel instead of silently omitting them.
- Add double opt-in or an explicit confirmation redirect, never auto-resubscribe unsubscribed addresses, rate-limit public write endpoints, sign/rotate visitor cookies, and remove hard-coded secrets. Separate a public click from a verified conversion.
- Make publishing capability-aware: only queue channels that have a working publisher and a plausible format; reserve quota atomically; add per-channel rate/capacity limits.

**Acceptance:** an end-to-end test walking the real redirect chain yields per-platform landing/listen/signup counts; LinkedIn, X and Buffer posts show measured metrics; `/listen` has a deliberate canonical/indexing test; unsubscribed addresses cannot be re-subscribed without confirmation.

---

### F-07 (High) — Post-performance labels and content decisions are biased by age, platform and selection

**Evidence**

- A clip post is scored once, at the first successful refresh at least six hours after posting (retries can push it later); `slot_learned_at` prevents later scores from being learned (`web_interface.py:2862-2887`, `social_studio.py:656-700`). A post's learning score is therefore frozen at its first eligible snapshot, not at a comparable maturity point. Later daily snapshots may exist but do not update the learning signal.
- `social_engagement_score` is a mixture of two scales: engagement rate (`0.2 + engagement/reach*20`, saturating at 9%) when reach exists, or absolute engagement (`0.2 + engagement/25`) when it does not (`social_engagement.py:717-732`). Bluesky has no reach; YouTube/Meta do. Pooling these scores across platforms makes platform mix look like timing/style lift.
- Arm experiments use n ≥ 3 posts per arm, a 15% mean difference and a 0.05 absolute lift, with no confidence interval, stratification, sequential-testing control or holdout (`growth_loops.py:436-502`). The randomization unit is the episode, while the analysis unit is the post; eight platforms from one episode are treated as independent samples. CTA exposures are posts, not verified users/episodes, and any `cta_arm` query parameter can stamp the arm.
- The content opportunity score compares lifetime episode activity to an all-time category median (`content_amplification.py:2436-2450, 3059-3106`). Fresh episodes are structurally below older ones and get prioritized for "repromote"; old winners are recycled. A default autopublish threshold of 85 admits only the two highest tiers (90 and 87), so the autopilot usually fires either on "new episode is below lifetime median" or "evergreen winner".
- Timing experiment off by default; amplification ignores learned slots (F-05). The first-eligible-snapshot label rewards early spikes over durable performance.

**Impact:** the system learns the wrong thing, or learns from noise, and amplifies the wrong content. This is the most plausible systemic contributor to "our posts are not doing well online" alongside channel/format fit.

**Required change**

- Measure every post at fixed age milestones (e.g. +24h, +7d, +28d) with platform-reported metrics and window provenance. Use the nearest matured snapshot as the primary label; keep all snapshots.
- Define platform-specific, objective-specific metrics (e.g. weighted engagement rate where reach exists, saves/shares per 1,000 views, follow/subscribe conversion). Analyze arms **within platform** or with platform as a blocking/stratified factor; never pool raw scores across platforms without normalization.
- Randomize at the correct unit and analyze accordingly (cluster by episode if episodes are randomized; pre-register cluster size). Set power/minimum sample based on observed variance, use sequential/Bayesian stopping rules or a fixed two-week holdout, and report uncertainty. Add a no-change control.
- Score content opportunities against **age-matched cohorts** (D7/D28, category, format, guest reach, season, release cadence). Feed realized social outcomes, not just podcast lifetime totals, into the next amplification decision.
- Fix timing labels and wire one learned slot model into both clips and amplification; or disable timing experiments until that is true.

**Acceptance:** a report from Episode A at D7 can be compared with Episode B at D7 within the same platform and format; a blind review of selected "top opportunities" shows no correlation with episode age; arm conclusions include confidence intervals and a pre-registered stopping rule.

---

### F-08 (High) — Podcast Reach advisory and headline metrics contain biased or contradictory comparisons

**Evidence**

- `podcast_advisory` treats every released episode as activity 0 if it has no measurement (`podcast_advisory.py:55-67`), biasing category/guest/duration medians downward and creating "benchmarks" from unmeasured episodes. Missing providers should exclude an episode, not score it zero.
- The 28-day forecast includes episodes with fewer than 28 days of history (`podcast_advisory.py:225-254`), so "first 28 days" medians are systematically low whenever recent episodes exist.
- "Largest geography" is `countries[0]` (`podcast_advisory.py:95-101`), but the list is sorted by `(provider, -value)` and mixes counts with percentage shares (`podcast_insights.py:1621-1658`); Apple rows are appended separately (`1660-1684`). "Strongest platform" sums every metric including both windowed `plays` and `lifetime_plays` (`podcast_advisory.py:79-86`), double-counting a provider that exposes both.
- Topline and sponsor export can disagree with `global_rollup` when Spotify daily rows are absent (`podcast_insights.py:771-862` vs `1114-1164`), while the export calls the same field "Downloads and plays". `global_rollup` also emits a combined total even when `period_alignment='directional'` (`1174-1179, 1238-1241`).
- YouTube multi-channel totals use the latest period present across channels without enforcing that all expected channels contributed (`podcast_insights.py:1468-1476`), so one stale/failed channel silently vanishes from the headline; legacy aggregate rows can also double-count during partial migration.
- Provider card freshness uses the latest period of **all** metrics, not only the displayed ones (`podcast_insights.py:158-208`), so a fresh subscriber snapshot makes stale plays look current. YouTube attribution marks episodes "current" whenever a stored row exists, regardless of capture age (`podcast_insights.py:552-557`).
- Source monitor marks an HTTP 200 as verified without content matching (`podcast_source_monitor.py:140-150`), and failures leave the registry status `available` while retrying (`164-172`), which upstream counts as available. Private "connected" status is based on any historical row (`235-241`).
- `"Refresh now"` runs a synchronous chain of provider crawls inside one request (`web_interface.py:3454-3504`), while the browser times out at 60–120s (`insights.js:246-264, 514`).

**Impact:** recommendations can point at the wrong geography, platform or episode; sponsor/export numbers can contradict each other; "current" labels cannot be trusted; the operator waits on a spinner that may time out while the server continues working.

**Required change**

- Fix advisory inputs: skip `measurement_status != measured`, require complete windows for cohort forecasts, compare like-for-like provider measures with an explicit basis, rank geographies within one measure, and show confidence/coverage alongside.
- Derive the top-line, summary cards and sponsor export from one shared `global_rollup` function; never display a combined number when alignment is directional without a prominent label.
- Enforce channel completeness for every multi-channel total; use visible metrics only for card freshness; compute YouTube attribution freshness from capture age.
- Make source verification content-aware; distinguish `available`, `retrying`, `stale`, `unavailable` explicitly and never count stale as verified; make "Refresh now" enqueue a background job and poll status.
- Add tests for unmeasured advisory episodes, censored forecasts, geography/provider ranking, missing Spotify daily rows, one-of-two YouTube channels, and stale card freshness.

**Acceptance:** every headline number matches the sponsor export; no advisory claim is derived from unmeasured or immature data; a single failing source cannot make all others look stale or unavailable.

---

### F-09 (High) — Podcast Reach is evidence-rich but not decision-grade for a human

**Evidence:** `/insights` has 10 top-level sections inside `<main>` plus a Growth Loops section appended after `</main>` (`insights.html:21-54`), including overview, summary, alerts, performance, platform mix, social media, web listening, "Recommended next moves", "Advisory intelligence", highlights, a deep dive with six more panels, guest reach, episode table, post engagement, platform history, availability, sources and definitions. There are at least four recommendation surfaces (`decision_intelligence`, `podcast_advisory`, `attention_items`, Growth Loops decisions) with different authority and labels. The same activity is named/defined differently across summary card, topline, rollup, episode activity and platform cards. Controls rendered for all roles include admin-only actions that fail with 403 after click (`insights.js:281-311`; role policy at `web_interface.py:17310-17331`). The primary top-line can silently change basis depending on which providers reported.

**Impact:** the page feels overwhelming even when the data is good. Operators cannot tell which number is canonical, which recommendation to act on, or whether a non-zero card is stale. This suppresses usage of the strongest analytics asset.

**Required change:** split the page into an **Executive Reach Brief** (one screen) and **Explore** (drill-down). The brief answers three questions in order: (1) Are we growing, on a like-for-like basis? (2) Which two or three drivers explain it? (3) What should we do next (max three actions with owner, effort, expected effect, confidence and experiment link)? Put freshness/coverage in a single status strip. Keep one canonical activity definition; label directional numbers as directional. Make Grow loops a child of the brief, not a separate competing recommendation feed. Hide/disable admin controls for non-admin roles. Add usability tests for "find the next best action in under 60 seconds".

**Acceptance:** a first-time operator can state the headline, the main driver and the next action in under 60 seconds; there is exactly one ranked "do this next" list; every number has one definition surfaced in context; the primary screen has at most four panels plus disclosures.

---

### F-10 (High) — Partner "two independent sources", flagship status and evidence verification are bypassable

**Evidence**

- Evidence independence uses raw `urlparse(...).netloc` (`partner_intelligence.py:783-796`, readiness at `1156-1168`, drafting at `3208-3211`). `www.example.org` and `example.org`, or two subdomains of the same publisher, count as independent sources. The curated Baker Publishing signal itself uses two subdomains of the same domain (`partner_discovery.py:43-44`).
- Every `public_figure` is classified flagship and receives `+4` mutual-value points plus `+6` priority bonus before any reach evidence is checked (`partner_intelligence.py:452-474, 760-770, 1220-1222`). Discovery coerces every non-brand, non-public-figure hint — including `charity` — to `public_figure`, so regional charity founders automatically get flagship treatment (`partner_discovery.py:186-190, 796-804`).
- Scoring uses raw substring matching over evidence plus operator-authored `research_summary` (`partner_intelligence.py:729-799`). Terms such as `new`, `book`, `story`, `care`, `global` match inside unrelated words (`news`, `Facebook`, `history`, `healthcare`); the type alone can award full editorial points. Flagship terms include broad words (`global`, `international`, `leading`, `acclaimed`) and any two count for non-brand types (`126-155, 466-471`).
- Evidence auto-enrichment defaults many providers to `review_required` (`3061-3065`), and `_fit_evidence` excludes that state (`440-449`), but there is no product action to verify, reject, replace or expire evidence. Automated discovery, conversely, writes headline evidence as `verified` (`partner_intelligence.py:4860-4870`) and can count toward the two-source gate, while first-party scraped evidence remains quarantined. `add_evidence` rejects a re-entered identical URL+fact as duplicate instead of allowing a verification transition (`3056-3092`).
- `create_prospect` has no domain/name uniqueness check (`813-850`); discovery uses a weak token-subset duplicate test (`4812-4835`); Apollo import only matches exact case-folded names (`2922-2931`). Old-year global discovery queries are never retired (`4607-4630`).
- Region inference checks publisher hints before ccTLD (`partner_discovery.py:266-280`), so a BBC/Guardian article found in a regional query is labelled Europe; coverage is English-only (`147-184, 365-415`).

**Impact:** the "recommended" list can be gamed or inflated, weak prospects look flagship, good auto-researched evidence cannot be promoted, and regional coverage is biased. This is why partner intelligence feels good but not trustworthy enough to scale.

**Required change**

- Canonicalize sources to registrable domain + organization identity; require truly independent domains; add regression tests for `www`, subdomains and shared publishers.
- Separate evidence-backed flagship status from partner type and stretch goals. Remove automatic flagship for public figures/brands; require explicit, source-linked reach signals (awards, bestseller lists, audience data). Fix discovery to preserve `charity` and other types.
- Replace substring scoring with token/phrase matching over **verified** evidence only; label operator summaries as claims, not evidence. Introduce calibrated scoring only after enough labeled outcomes, keeping a transparent rule baseline in shadow mode.
- Build an evidence verification workflow: verify/reject/replace/expire, actor, timestamp, note, source snapshot. Make auto-discovery evidence `review_required`. Link verification to the same row rather than treating re-entry as duplicate.
- Add duplicate detection by canonical name/domain on all creation paths; make imports transactional; retire stale-year queries; fix region inference priority and add non-English or explicitly scoped coverage.

**Acceptance:** `www`/subdomain pairs never satisfy independence; a non-notable `public_figure` is not flagship; a charity query imports as charity; every recommended partner has two independent, verified, fresh sources; every evidence status is actionable in the UI.

---

### F-11 (High) — Partner outreach compliance, suppression and outcome integrity are unsafe

**Evidence**

- **Hard-coded tracking secret.** `_tracking_secret` falls back to `"mirror-talk-partner-tracking-v1"` if no env secret is set (`partner_intelligence.py:4958-4968`). Anyone can forge tracked clicks/opens and opt-out links. It also reuses the dashboard session secret, so rotating sessions breaks already-sent links.
- **Suppression is not checked at send time.** `queue_approved_draft` checks suppressions, but the outbox worker sends `partner_outreach` without re-checking suppression or prospect status (`web_interface.py:12182-12205`). `record_opt_out` and bounce handling retire only drafts with no outbox id (`partner_intelligence.py:3873-3878, 3931-3936`), so an already queued/pending/retrying follow-up can still send after opt-out or bounce.
- **Outcome state is loose.** `record_outcome` accepts any outcome at any time, allows backward transitions (e.g. `contacted` after `booked`), accepts a draft id that may not belong to the prospect, and duplicate outcomes accumulate (`3622-3658`). The UI records outcomes against the latest queued draft, not necessarily the recipient who replied, and offers no notes or per-recipient selector (`partners.js:766-784`).
- **The learning loop is mostly bypassed.** The UI always submits a non-empty template id, so the "Auto (learned)" branch in `draft_pitch` never runs (`partner_intelligence.py:3268-3284`; `partners.js:114-115, 829`). Even when called, `pitch_performance` orders rows by bookings/meetings/replies/volume before the "first n≥3" selection, not by the stated highest meeting rate (`3489-3514`); `sent` includes handed-off but unconfirmed rows and follow-up drafts double-count the original thread. Rates have no confidence intervals or exploration.
- **Compliance UX.** Plain-text emails have no visible unsubscribe/privacy footer; only `List-Unsubscribe` headers exist (`4990-5007`, bodies at `3329-3338, 3665-3675`). Opens store User-Agent and count link-scanner/prefetch hits, while the docstring says no personal data is stored (`5027-5064`). Inbound webhook auth is a shared static header secret, not signature/timestamp verification (`web_interface.py:14722-14743`). Viewer-role GET responses expose full contact/outreach data.
- **SSRF.** `create_prospect` accepts localhost/private addresses as websites; public-web discovery uses raw `urlopen` for robots/pages/sitemaps/WordPress API URLs, and WordPress API URLs extracted from page HTML are fetched without host allow-listing (`partner_intelligence.py:1737-1765, 2021-2143`). Redirects are followed after initial host checks.
- **Workflow.** No reject/close/withdraw action for prospects; create form omits `public_figure`, `brand` and region; there is no edit endpoint for organisation, type or region; partial Apollo/suggestion imports can leave half-created records; frontend and backend stage logic disagree for multi-recipient mixed states.

**Impact:** compliance risk (sending after opt-out, forged tracking, scanner-inflated opens), incorrect relationship history, and a "learning" loop that mostly does not learn. These block scaling outreach even when the research quality is high.

**Required change**

- Fail closed on missing dedicated tracking secret in production; issue purpose-specific secrets; add global tracking-off switch and lawful-basis/retention gate. Update click/open records to avoid storing unnecessary UA; exclude known prefetch/bot traffic from open rates or label opens as directional.
- Re-check suppression, prospect status and active-outreach conflicts **inside the outbox send transaction**; cancel pending/retrying partner outbox rows on opt-out/bounce/complaint; apply suppression across duplicate prospects/aliases per policy. Add visible plain-text unsubscribe + privacy footer and one-click support.
- Make outcomes immutable events with state-machine validation, per-recipient attribution, structured reasons, and UI notes/confirmation. Use confirmed sends as the denominator; exclude/separately tag follow-ups; use confidence intervals and an explicit exploration rate. Expose an "Auto (learned)" option and fix performance selection.
- Harden SSRF: validate every URL and every redirect hop against public-IP rules, disable or revalidate redirects, cap response size/time, and don't trust embedded WordPress API roots without host checks.
- Add missing CRUD/reject/close flows, align stage logic to one server source, make imports transactional, and restrict sensitive viewer fields.

**Acceptance:** zero sends to suppressed recipients even when already queued; forged tracking is impossible without the dedicated secret; an opt-out cancels all queued partner mail for that thread; outcome history is monotonic and attributed to a recipient; learned-template selection is actually reachable and statistically bounded.

---

### F-12 (High) — Guest and planning workflow state is split, non-atomic, and violates read-only invariants

**Evidence**

- **Two disagreeing guest lifecycles.** Canonical application state lives in `guest_applications`, but the dashboard, booking and email code still read legacy `guests.email_status` / `is_processed`. The decision-email path updates only the legacy fields and never transitions the application (`web_interface.py:8279-8288`), while `update_guest_application_status` updates only the application and never the legacy projection (`8042-8057`). Accepting via the application API leaves booking-link resend disabled (`app.js:1312-1320`), "Move to Planning" disabled (`app.js:1330-1341`) and dashboard status "unprocessed" (`web_interface.py:6836-6860`) even though the canonical workflow says accepted.
- **Non-atomic quick decisions and broken reset.** `update_guest_status` mutates the legacy guest first, then tries the canonical transition (`web_interface.py:8006-8034`). Invalid transitions raise after the first write already committed; the route catches only `WebInterfaceError` (`16260-16274`), so the API errors after partial mutation. "Reset Decision" sends `unprocessed`, but `mark_guest_unprocessed` does not clear `email_status` and accepted/rejected → submitted is not a valid transition (`database.py:3172-3174, 3234-3240`; `lifecycle.py:17-20`), so reset fails for exactly the guests it targets.
- **Optimistic concurrency is optional.** `update_guest_by_id`, `upsert_interview` and episode updates substitute the current row version when the caller omits `row_version` (`database.py:954, 1471, 1870`); several UI actions omit it (e.g. `planning.js:2669-2675, 3323-3329`, `operations.js:957-968, 1309-1341`), and `update_guest_status` has no version check. Stale clients silently overwrite concurrent work instead of receiving a conflict.
- **A GET endpoint writes and calls the web.** `GET /api/planning/ai-copilot` runs auto-research for top candidates (`web_interface.py:6235-6264`), which persists guest research via `update_guest_by_id` (`7322-7349`). This contradicts the canonical rule that reads must not persist lifecycle state (`CANONICAL_WORKFLOW.md:24`). Failed research is cached as `failed` and skipped forever; successful research has no TTL (`7331-7334`).
- **Action queue has dead ends and misses canonical work.** It excludes `needs_information`, never queues accepted guests with no interview, hides overdue interviews (`days_until < -1`), only shows scheduled-episode blockers within 14 days, and ignores archived dispositions in the workflow projection (`web_interface.py:5345-5698`; `workflow.py:139-146, 222-248`). New guest review is scored only by age (95 at seven days, else 68), not fit/value/capacity.
- **Caches hide changes.** Non-AI payloads are cached 300 seconds (`web_interface.py:5141-5147`); guests payload embeds the action queue and workflow context (`5775-5841`), but interview/episode writes invalidate only `operations`/`planning` (`8645, 9684, 10279-10304`), and guest writes invalidate only `guests`/`guests_lite` (`8056`). Refresh buttons on Dashboard/Operations re-fetch the same cached payload (`operations.js:1993, 2053-2065`; `app.js:1814-1837`).
- **Planning projection can write back presentation values.** `list_planning` overwrites projected `guest_name` with a matched guest's name (`web_interface.py:6140-6143`); scheduling then spreads that projected object into a save (`planning.js:3192-3225`). Depending on the link this can persist the substituted name or fail the guest-name validation (`web_interface.py:9613-9621`).
- **Release/delivery feedback is misleading.** `_normalize_episode_release_status` silently converts `released` + future date to `scheduled` and accepts `released` with no date (`web_interface.py:707-731`). `send_episode_release_email` does not require `release_status == "released"` (`11224-11257`). The release UI has no confirmation prompt and always reports "sent" without checking outbox state (`planning.js:1522-1553`); operations/decision UIs similarly ignore `email_delivery` while the email is only queued/retrying.
- **Policy conflict on default automation.** The learning worker defaults RSS auto-release and transcript auto-sync to true (`web_interface.py:4950-4956, 5092-5097, 3688-3693`), and `apply_lifecycle` auto-confirms releases and imports linked transcripts (`rss_release_reconciliation.py:764-818`). That contradicts the documented rule that transcript sync be previewed and explicitly approved (`AGENTS.md`; `CANONICAL_WORKFLOW.md:23-25`). This needs an explicit governance decision and alignment, not an implicit default.
- **Funnel friction.** Intake prefill links put name and email in query parameters (`web_interface.py:7895-7908`), which can leak into logs/history/referrers. There is no returning-applicant status page or cross-device resume, and local draft data persists indefinitely in localStorage (`intake.js:23, 122-160`). Interview editors offer a `tentative` confirmation state and "Mark Pending" transition that the lifecycle rejects, and completed/no-show interviews cannot be edited normally (`operations.html:150-163`; `operations.js:747-767, 1331-1341`; `lifecycle.py:21-32`).
- **Learning gap.** The action queue is rebuilt from all guests/interviews/episodes (`web_interface.py:5295-5310`), and released-episode performance is not fed back into planning/recommendations in one explainable model; post-release orchestration (guest kit, social, newsletter, PR/partner) is fragmented.

**Impact:** wrong guest states, lost booking eligibility, silent overwrites, slow/stale dashboards, writes during page loads, and no trustworthy operational loop from intake to release.

**Required change**

- **One guest workflow service / transaction boundary:** choose `guest_applications` as source of truth; update the legacy projection in the same transaction as every transition. Use the same helper for decision emails, quick status, application status, and resets. Validate before any write; return 409 on invalid state or missing/stale `row_version`.
- Make `row_version` mandatory on all update APIs and UI calls; add explicit conflict UX to Operations. Make deletes audited and require typed confirmation based on canonical state, not legacy flags.
- Remove writes and web calls from GET. Auto-research becomes an idempotent background job with TTL, retry and visible status.
- Rebuild the action queue as a cached **next-best-action** read model covering every canonical state (needs information, accepted-without-interview, overdue completion, early release blockers, archived exclusions), ranked by explainable value/risk/effort/capacity. Never return presentation-derived values as editable identity fields; serialize immutable IDs plus editable fields separately.
- Fix cache invalidation across all three workspaces or replace it with versioned read models; make "Refresh" force a fetch or clearly state data age.
- Gate release communications on canonical `released` + release evidence; add confirmation for release emails; surface outbox status (queued/sent/failed/retrying) inline for every send action. Make RSS lifecycle/transcript auto-apply an explicit environment/policy decision, default safe, with visible state and approval semantics consistent with the canonical workflow.
- Intake: opaque signed prefill token, returning-applicant status and resume, expiry/clear for local drafts, prevent silent re-application reset, instrument funnel steps. Generate interview status/confirmation options from the lifecycle and allow editing completed/no-show records without forcing a backward transition.
- Create one release-to-learning pipeline: readiness → RSS-confirmed publication → T+24h/T+7d/T+28d episode/social performance → versioned planning prior update → next episode recommendation; add a post-release checklist state machine with owners and due dates.

**Acceptance:** every canonical transition updates both projections atomically; reset/re-decision works or is deliberately disallowed with a clear message; no GET mutates data; stale writes return 409; dashboard/operations refresh within one second of a mutation or show explicit data age; queue covers all canonical next actions and is explainable; each released episode has matured performance attached and visibly used or explicitly excluded by the planner.

---

### F-13 (Medium) — Public endpoints, alerts and worker health are not yet production-grade

**Evidence**

- No rate limiting on `/go`, `/r/amplify`, `/l/...`, `/listen/...`, `/api/newsletter/subscribe`, `/api/intake`, `/api/booking/confirm`. Login/recovery throttling exists but does not cover these.
- Hard-coded fallback secrets exist in funnel hashing (`social_funnel.py:63-68`), newsletter tracking (`newsletter.py:2614-2623`) and partner tracking (`partner_intelligence.py:4958-4968`).
- Social collection `due()` is true only if there is no row at all for today (`social_analytics.py:99-106, 351-383`; `social_engagement.py:90-97`). Bluesky is always written first, including a failure row, so one run clears `due()` for the day even when Meta/Bundle/Threads failed. `collect_bundle` marks every later platform `plan_required` after the first 403 (`social_analytics.py:290-348`).
- Alert delivery is largely in-page. Server-side Google/source/OpenPodcast failures have status fields and sometimes audit rows but no push notification; only the owner Mac collector sends macOS notifications. Worker-cycle errors are kept in process memory (`web_interface.py:1071-1087`), so they vanish on restart and are not shared across replicas. `growth_loop_runs` errors do not surface as an alert type.
- Source monitor retry loop: a single unavailable source makes the 24-hour freshness gate fail, so the next hourly cycle re-crawls all public sources; any HTTP 200 counts as verified (F-08).
- Amplification worker rebuilds up to 200 opportunities × two CTA variants × ~19 platforms every five minutes, even though only a handful meet the threshold (`web_interface.py:1948-1975`; `content_amplification.py:3105-3144`).
- Reach page loads recompute several full-table analytics views plus fuzzy catalog matching on every request (`web_interface.py:3350-3388`; `podcast_insights.dashboard`; `podcast_source_monitor.status`), with no shared cache.

**Required change:** public rate limits + bot defenses + body caps + signed/rotated secrets; per-source daily collection state and retries; background jobs with leases and persisted status for Reach refresh; content-aware source verification; alert routing to email/Slack with ownership/dedup/snooze; persist worker health; add bounded caches/read models for Reach and opportunities. Batch/limit expensive CPU work.

**Acceptance:** a failed provider retries without being blocked by another provider's success; no public write endpoint can be scripted at unbounded rate; every critical failure produces a durable alert within one cycle; no process-local health is required to diagnose a failure.

---

### F-14 (Medium) — Architecture concentration makes safe growth changes slower than they need to be

**Evidence:** `web_interface.py` is 17,628 lines; `partner_intelligence.py` 5,630; `content_amplification.py` 3,358; `schema_manager.py` 3,288. The legacy Streamlit surface still coexists. There are 1,267 tests, which is a strength, but some tests encode broken behaviour (`utm_source=landing`) or test synthetic rows that the real writers cannot produce. The tracked local DB being 36 migrations behind code also shows the environment can drift from the schema.

**Required change:** do not rewrite. Extract domain services behind the existing routes one at a time (`availability_policy`, `growth_evidence`, `experiment_registry`, `post_performance`, `reach_brief`, `partner_learning`, `alerting`), with characterization tests and read-model adapters. Never change multiple high-risk domains in one deploy.

**Acceptance:** new growth logic lives in focused modules with direct tests; `web_interface.py` only parses requests and orchestrates; no regression in existing contract tests.

---

## 5. Target operating model: the Closed-Loop Growth System

### 5.1 The growth equation and metric tree

Track one outcome tree, not a pile of vanity counters:

```
Qualified guest supply
  → Interviewed & published episodes
  → Discoverable reach (search, platforms, partners, guests)
  → Engaged consumption (depth, return, completion, saves/follows)
  → Owned audience (email, site, community)
  → Advocacy (guest shares, partner introductions, referrals)
  → Qualified guest supply (loop closes)
```

Every metric belongs to a node, with a definition, source, grain, window, owner, freshness target and known limitations. Separate **volume** from **quality** and **earned** from **paid** and **owned**. Do not sum unique people across platforms; do not count impressions as consumption; do not call opens "reads".

### 5.2 The Closed-Loop Contract

Every loop must declare and implement all nine fields before it can be enabled or promoted:

1. **Owner and decision** — named role, decision cadence, maximum change per cycle.
2. **Sensor** — canonical metric + definition + query version + freshness SLA.
3. **Evidence snapshot** — immutable hash-linked snapshot used by each run.
4. **Policy/experiment** — baseline vs treatment, assignment unit, sample/power rule, guardrails, stopping rule.
5. **Action binding** — exactly what setting/content/queue changes, where, and under what approval.
6. **Outcome** — matured result measured at pre-declared windows, with uncertainty.
7. **Guardrails** — brand safety, deliverability, consent, volume caps, cost cap, audience overlap, cannibalization.
8. **Rollback** — one-click/manual and automatic revert with audit.
9. **Review** — expiry/review date, drift monitoring, promotion/demotion gate.

A loop without all nine is **Experimental/Read-only** and cannot change production behaviour.

### 5.3 Autonomy ladder

| Level | System may | Human must | Promotion gate |
| --- | --- | --- | --- |
| L0 Observe | Collect and display evidence | Everything else | Data contract + freshness tests |
| L1 Recommend | Rank options with reasons | Decide/act | Evaluation of recommendation quality on historical cases |
| L2 Draft | Create copy, plans, schedules, partner research | Approve, edit, send/publish | Quality review, source-grounding and safety checks |
| L3 Bounded auto-apply | Apply reversible internal settings within caps (e.g. internal ranking weights, suggested slot order) | Set caps, monitor, override | 2 consecutive successful shadow cycles + no guardrail breach + kill switch tested |
| L4 Self-optimize | Run bounded experiments and promote internal policy versions | Own policy, review drift and exceptions | Existing recommendation-learning style gates: shadow mode, drift rollback, manual kill switch |

Guest email, calendar reconciliation, external publication and destructive actions remain human-approved unless a separate governance decision explicitly changes them (consistent with `AGENTS.md` and `PRODUCTION_GOVERNANCE_REVIEW.md`). "More autonomous" means fewer manual calculations and handoffs, not unreviewed external side effects.

### 5.4 Architecture blueprint

Add these layers around the existing SQLite/outbox foundation; do not duplicate immutable raw evidence:

1. **Identity and attribution graph** — person/guest → application → interview → episode → platform content → social post/newsletter issue → tracked visit → conversion. Canonical IDs, aliases and merge history. Every externally shared link carries a signed visit token (source, campaign, post, content arm).
2. **Evidence ledgers** — reuse `growth_metric_observations` (immutable, revisioned) and workspace-specific observation tables. Add normalized semantic series tables or views: `metric_key`, `grain`, `window`, `source_class`, `authority_rank`, `is_additive`, `dimensions_hash`.
3. **Metric registry** — machine-readable definitions, owners, additivity, overlap groups, freshness, allowed denominators. Code reads the registry; UI shows the definition at point of use.
4. **Experiment and decision store** — one experiment registry; assignments, exposures, metric evaluations, decision log, actions, outcomes, rollbacks. Loop runs reference `evidence_snapshot_id` and `experiment_id`.
5. **Read models / briefs** — per-workspace cached projections: `reach_brief`, `growth_brief`, `partner_pipeline`, `release_pipeline`, `next_best_actions`; invalidated by evidence version. Heavy analytics never runs in a page request.
6. **Activation adapters** — social publisher, outbox, calendar, newsletter, internal ranking. Idempotency key + approval policy + suppression/policy check at execution time + provider reconciliation.
7. **Learning and ops** — maturity scheduler, evaluation, drift detection, guardrails, alert router, runbooks, audit trail.

### 5.5 What to build vs reuse

Reuse the existing `recommendation_learning` governance pattern (versioned policy, shadow cycles, evidence-gated promotion, automatic drift rollback, manual kill switch) as the template for growth-loop governance (`recommendation_learning.py:290-360, 456-630`). Reuse `growth_metric_observations` as raw evidence. Reuse `automation_runs`/audit patterns. Do not create a fourth experiment system; unify `growth_experiments`, loop arms and CTA variants under one registry.

---

## 6. Implementation plan by workstream

Each workstream lists: outcome, scope, key changes, and acceptance. Suggested owners use the five leadership roles; one accountable owner per workstream.

### WS-1 — Guest-entry safety, booking and capacity (Weeks 1–2)
**Owner:** Software Engineering + Data Engineering (with UI/UX for intake/booking/availability screens)

- **Intake lockdown first:** public intake returns a receipt only; no name-only identity matching; opaque emailed token for existing-identity updates; agency referrals require verification and cannot attach CC recipients; re-application preserves accepted decision and booking eligibility; rate limiting/human verification (F-00).
- Add `booking_closed_periods`/break policy domain object and server-side Availability Policy Engine; refactor all booking/reschedule/proposal/operator paths to call it (F-01).
- Atomic overlap+buffer check and idempotent confirm; public endpoint limits; link pausing and waitlist/next-open UX; expire/gate reschedule tokens; degrade gracefully when Google Calendar is down and show guest-local + host times.
- Availability UI reads reason codes from the engine instead of regexing Google event titles; show closed periods as first-class objects.
- Tests: intake takeover/CC injection/re-application security; break dates, multi-day breaks, proposal options in breaks, DST, buffer, concurrent confirm, operator-sourced reschedule, Google outage, role/CSRF.

**Accept:** F-00 and F-01 acceptance pass; no slot shown that the server will reject; no public response exposes guest data.

### WS-2 — Evidence integrity and metric registry (Weeks 1–4)
**Owner:** Data Engineering

- Week 1: freeze autonomous loop writes behind a flag; add read-only production baseline report (data counts, freshness, metric coverage, loop outputs, booking/reschedule/closed-period checks).
- Fix F-02 immediately (per-family latest period/freshness; exclude public listing source class from KPI recency).
- Add canonical evidence query layer + snapshots, data-quality checks (duplicate inflation, missing dates, revision leaks, non-additive sums, coverage gaps), metric registry, and loop evidence snapshots.
- Backfill derived/read-model tables from immutable evidence; never rewrite raw observations. Rehearse migrations on empty/current/legacy copies and restore.

**Accept:** every KPI has one definition and family-level freshness; every loop decision references a snapshot; duplicate-inflation checks pass; full test + migration/restore gate.

### WS-3 — Connector reliability and reach data trust (Weeks 2–5)
**Owner:** Data Engineering + Software Engineering

- Fix Google error classification and per-channel isolation (F-04). Add audit events for failures.
- Per-source collection state, retries/backoff, timeouts, total deadline, source verification content matching, stale/unavailable distinctions, website/OpenPodcast failure recording.
- Content-matrix/snapshot identity for lifetime exports; cap/compact moving-period observations; indexes for current view; background Reach refresh jobs.
- Advisory and rollup correctness fixes from F-08.

**Accept:** no transient failure is marked revoked; partial multi-channel result is explicit; source verification requires a content match; stale data never appears current; refresh is non-blocking; advisory tests cover unmeasured/censored/partial data.

### WS-4 — Unified experiment and learning engine (Weeks 3–7)
**Owner:** Data Engineering + Software Engineering

- One experiment registry; assignment/exposure/outcome tables; evidence snapshot link; action binding; rollback; expiry/review.
- Fix writer/learner contract and real-path integration test for social signals; fix meta arm fields; unify slot-model writer; remove double counting.
- Post-level maturity snapshots at +24h/+7d/+28d; platform-normalized, objective-specific metrics; age-matched content scoring; within-platform/stratified analysis; power/stopping rules; holdouts.
- Enable only loops that pass the Closed-Loop Contract; others run in shadow/read-only with an explicit status.

**Accept:** every active loop passes contract audit; no decision can cite missing/immature evidence; timing/copy/art/CTA conclusions show confidence and holdout; revert works and is tested.

### WS-5 — Social, SEO and content growth engine (Weeks 4–8)
**Owner:** Social Media & SEO + Software Engineering + UI/UX

- Phase 1 (fix instrumentation): carry signed source/campaign/post/arm token end-to-end; record originating platform on every event; fix host UTMs; double opt-in and anti-abuse; remove hardcoded secrets.
- Phase 2 (fix measurement): LinkedIn/X direct metrics, Buffer post metrics, eligibility by provider id; content coverage dashboard by channel; capability-aware publishing; atomic quota reservation.
- Phase 3 (SEO): decide `/listen` strategy; if keeping campaign pages, canonicalize to the WordPress episode/landing target and keep `noindex`; otherwise make indexable with `PodcastEpisode` JSON-LD, Open Graph dimensions, sitemap submission, internal links. Build a search-demand map from GSC queries, transcripts, YouTube search/retention, Spotify impressions/search, guest/partner topics; map to pillars and episodes; flag gaps/cannibalization.
- Phase 4 (content system): per-episode brief → platform-native assets (flagship clip, shorts, carousel, text, newsletter section) → pre-queue quality gates (hook, factual grounding, captions/alt text, link validity, CTA fit) → per-channel capacity/suitability → D7/D28 review. Build a standing experiment backlog (hook, format, CTA, channel mix, posting window); no more "pack to every channel" default without evidence.

**Accept:** end-to-end attribution test passes; every published post has coverage status and D7/D28 label where the platform permits; promoted URLs have deliberate canonical/index state; channel mix changes are experiment-driven.

### WS-6 — Podcast Reach executive brief and Explore (Weeks 4–7)
**Owner:** UI/UX + Data Engineering + Software Engineering

- Restructure `/insights` into Executive Reach Brief + Explore. One canonical activity definition and one ranked "next moves" area. Coverage/freshness strip. Move growth loops under the brief; remove competing recommendation areas from the primary screen.
- Role-aware controls; async refresh with status; clear directional/partial labels; "What changed and why" explanations linked to evidence.
- Usability tests: 5 operators, time-to-answer, comprehension of canonical vs directional totals, mobile/tablet/keyboard/zoom/reduced motion. Keep "not measured" explicit; never show zero as a stand-in.

**Accept:** F-09 acceptance passes; no headline number differs from sponsor export; primary view ≤4 panels plus disclosures; accessible and responsive tests pass.

### WS-7 — Partner Intelligence 2.0 (Weeks 6–10)
**Owner:** PR & Growth + Data Engineering + Software Engineering + UI/UX

- Fix scoring foundations: registrable-domain independence; no auto-flagship by type; preserve charity type; token/phrase evidence scoring; separate operator claims from evidence; restrict flagship terms to high-specificity signals.
- Evidence verification workflow + UI; transactional imports; duplicate resolution by canonical name/domain; fix region inference and query retirement; broaden language/region coverage deliberately.
- Outreach safety: fail-closed dedicated tracking secret, send-time suppression/status re-check, cancel queued mail on opt-out/bounce, plain-text footer, prefetch-safe opens, SSRF hardening, least-privilege read DTOs, retention job.
- Outcome loop: per-recipient immutable outcomes, state machine, structured decline reasons, notes; confirmed sends denominator; follow-up separately tagged; confidence intervals and exploration; "Auto (learned)" template option; feed outcomes into discovery/lookalike/ranking in shadow mode.
- UX: create form complete; edit/reclassify; reject/close; per-recipient outcome; stage logic single source of truth; paginated/summary API.

**Accept:** F-10/F-11 acceptance passes; zero suppressed sends in tests including already-queued rows; recommended list reproducible from evidence; partner workspace supports full lifecycle without hidden endpoints.

### WS-8 — Guest state, workflow and editorial loop (Weeks 3–9)
**Owner:** UI/UX + Software Engineering + Data Engineering

- **State unification:** one transactional guest workflow service; canonical application status + legacy projection updated together; atomic decision/reset; mandatory `row_version` with 409 handling; no writes in GET; audited deletes; single navigation/filter vocabulary (F-12).
- Intake: opaque prefill token instead of PII in URL; returning-applicant status page; cross-device resume; local draft expiry; step-level conversion/source instrumentation; returning accepted guests keep booking access.
- Dashboard: next-best-action read model covering every canonical state; explainable ranking (SLA + fit + value + effort + capacity); saved views; one primary action per record; workloads; cross-workspace cache invalidation/versioning or forced refresh.
- Planning: single release pipeline from readiness to publication to matured episode/social outcomes; equal-age performance priors; season/break-aware recording capacity; no presentation values written back; release/transcript automation policy aligned with governance; post-release checklist state machine across guest share kit, social, newsletter, PR and partner teams.
- Interview/release UX: options generated from lifecycle; edit completed/no-show without invalid status; confirmation before release send; inline queued/sent/failed delivery state.
- Keep all communication/publication approvals; surface them as clear next actions with due dates.

**Accept:** F-12 acceptance passes; no 500-after-partial-write; stale writes return 409; no GET mutates; top-10 queue items are explainable and served from a read model; released episodes attach D7/D28 performance and the planner shows whether/how it was used.

### WS-9 — Platform, security, observability and enablement (Weeks 1–12)
**Owner:** Software Engineering + Data Engineering

- Public endpoint rate limits/body caps/CSRF-origin checks appropriate to each endpoint; signed/rotated secrets and production fail-closed checks; no PII in URLs; SSRF/redirect controls.
- DB-backed leases for every scheduled worker (including growth loops, social analytics/engagement, partner engine, newsletter, amplification), idempotency keys, persisted worker health, retries/dead-letter, alert router (email/Slack) with dedupe/owner/snooze.
- Read-model caches and indexes; move heavy work off request threads; keep SQLite while exit criteria hold; monitor lock latency, write volume, backup/restore time.
- Modularize incrementally along domain boundaries; add contract/golden tests before extraction; update runbooks/ownership docs.

**Accept:** no process-local state is required to diagnose a failure; every critical pipeline has a freshness/error alert; load tests meet agreed latency; migration/restore rehearsal passes.

### WS-10 — Governed autonomy rollout (Weeks 9–12+)
**Owner:** All five leaders; data/engineering operate the gate

- Certify each loop against the Closed-Loop Contract. Start every changed loop in shadow/read-only; compare against current behaviour on production-like data before writing derived outputs.
- Promote only after shadow parity, evidence sufficiency, guardrail tests, rollback test and a named owner sign-off. Cap changes per cycle and require manual review of exceptions.
- Quarterly policy review: retire stale loops, re-baseline metrics, audit suppressions/consents/retention, review bias and vendor dependence; publish a plain-language "what changed and why" digest.

**Accept:** autonomy level is displayed for every loop; kill switch and revert tested; no unreviewed external side effect.

---

## 7. Sequencing and milestones

| Milestone | Weeks | Primary deliverables | Exit gate |
| --- | --- | --- | --- |
| M0 Baseline & containment | 0–1 | Read-only production baseline; backup/restore verified; loop autonomy frozen; P0 fixes designed; regression tests for F-01/F-02 written first | Baseline signed off; backup restore verified; failing tests reproduce defects |
| M1 Safety & truth | 1–4 | WS-1 complete (F-00 intake lockdown + F-01 booking); F-02 fixed; F-03 evidence layer; F-04 connector classification/isolation; metrics registry; public rate limits/secrets | No public guest data leak/overwrite/CC injection; no booking on breaks; dashboard not zeroed; no revoked misclassification; zero duplicate-inflation in loop evidence |
| M2 Measurement & brief | 4–7 | WS-4 foundation; WS-6 Reach brief + Explore; WS-5 instrumentation/SEO/measurement; advisory fixes | End-to-end attribution works; D7/D28 coverage live; Reach primary view ≤4 panels; sponsor export matches |
| M3 Closed loops | 6–10 | WS-5 content experiments; WS-7 partner 2.0; WS-8 workflow; WS-9 reliability/alerting | Every active loop passes contract; partner suppression/compliance tests pass; intake/queue/planning loop live |
| M4 Governed autonomy | 9–12 | Shadow evaluation, promotion board, drift/rollback, quarterly review pack; remaining scale work | 2 consecutive clean cycles per promoted loop; kill switch/revert demonstrated; KPI review |

Dependencies: WS-1 and F-02 are independent and go first. WS-4 depends on WS-2 evidence snapshots. WS-5 measurement depends on WS-4 schema for D7/D28 and attribution. WS-6 content depends on F-02/F-08 correctness but UX structure can begin in parallel. WS-7 safety fixes (secret, send-time suppression, SSRF) start in Week 1; scoring/model work follows. WS-10 never starts before M1.

---

## 8. Data and migration blueprint

No code in this audit; table names are design proposals to be validated in review. Use expand-only migrations on top of migration 83, one concern per migration, rehearsed on empty/current/representative legacy copies. Never mutate raw immutable observations.

**Likely new schema concerns (roughly 6–10 migrations):**

- `booking_closed_periods` (+ audit events), with indexes on date range.
- Loop governance extensions: `evidence_snapshot_id`, `experiment_id`, `status`, `reversible`, `reverted_at/reason`, `review_at`; `growth_loop_leases`; unique keys for idempotent signal ingestion/derived observations.
- `experiment_assignments` (experiment, unit type/id, arm, assigned_at, metadata, unique per experiment/unit), `experiment_exposures`, `experiment_evaluations` (candidate vs baseline, metric, window, estimate, interval, guardrails, decision). Make existing `growth_experiments` the registry by adding missing columns rather than creating a parallel table.
- `social_post_metric_snapshots`/milestone view keyed by post, platform snapshot date and age window; or extend existing `social_post_engagement`/delivery metrics with maturity fields and a view.
- Partner: canonical org/domain aliases, duplicate review, evidence verification events, per-recipient outcome linkage, domain/person suppression keys, tracking-secret version; constraints for active outreach idempotency.
- Opaque invitation tokens for intake/booking prefill; conversion events for intake steps; read-model/version tables or caches for Reach/Growth briefs.

**Data rules**

- Raw evidence is append-only. Corrections create revisions; they never overwrite.
- Derived tables/read models are recomputable from raw evidence + query version. Backfills are idempotent, batched, pausable, resumable and audited.
- Denormalized totals carry a semantic key: metric, window, grain, scope, source authority, is_additive, query version.
- Every automated decision stores `evidence_snapshot_id`, policy version, confidence/uncertainty, and rollback pointer.
- Personal data minimization: no email in URLs/logs; aggregate reporting only; retention/deletion jobs for partner contacts and tracking events; consent state cannot be upgraded by an unauthenticated request.

**Read-model rule:** a page request reads a cached brief version; it does not recompute cross-provider analytics. Invalidate on evidence-version change and expose `generated_at`, `data_through`, and partial/stale status.

---

## 9. UX blueprint

### Guest intake and booking

- Clear, short three-step form stays; add persistent "what happens next" status page accessible by opaque token/magic link.
- Booking page always shows effective policy: "Booking is closed for a production break. Reopens 12 Jan. Join the notification list." If open, show only server-confirmed slots with local timezone and buffer-aware availability.
- Reschedule page behaves identically to new booking; no separate hidden exception logic.
- Accessibility/keyboard/error recovery preserved; no PII in shared URLs; local draft clearly device-bound.

### Operations, Dashboard, Planning

- One primary next action per record, with why-now, owner, due date and expected outcome. Progressive disclosure for secondary actions.
- Dashboard queue ranked by a transparent blend of SLA risk, fit/strategic value, expected effort and capacity; saved views by owner/domain.
- Planning shows a single release timeline and per-episode "growth handoff": social assets, newsletter, guest share kit, partner/PR, each with status/owner.
- After release, a "What we learned" block surfaces D7/D28 outcome vs matched cohort and links to the experiment or next action.

### Podcast Reach

- **Executive Reach Brief (default):** one headline definition; growth vs prior comparable period; "what changed" drivers; three actions; coverage/freshness strip; "what we don't know" list.
- **Explore:** all current deep-dive panels, filters, episode table, provider cards, definitions, source connections — reachable via one clear drill-down.
- Replace multiple recommendation cards with one ranked list; everything else is evidence supporting an item.
- Hide admin-only controls for viewers/operators; put sensitive local commands behind an explicit "Troubleshooting" disclosure with copy-only action and explanation; make refresh asynchronous with progress.

### Social Studio and Partner workspace

- Social: show per-channel coverage/measurement status; disable unsupported channels; a single "next post to review" queue; D7/D28 performance tiles by post with age/cohort; explain why an episode is recommended with factors, not just score.
- Partner: one pipeline stage per prospect, reject/close and edit controls, evidence health as actionable tasks, per-recipient timeline, visible "why recommended" factors, explicit auto mode indicator, plain-text-safe unsubscribe notice preview. Remove auto-selected recipient surprise by exposing the setting.

---

## 10. Reliability, security and governance controls

**Security/compliance (Week 1–2 quick fixes, then ongoing):**

- Remove all hard-coded fallback secrets for public/partner tracking; in production, fail startup/route if required secrets are missing; use dedicated keys per purpose; document rotation.
- Rate limit and cap bodies on every public write/redirect endpoint; bot mitigation on analytics events; double opt-in for newsletter; never upgrade unsubscribed → subscribed without confirmed consent; no PII in URLs/logs; least-privilege response DTOs and retention/deletion jobs.
- SSRF-safe fetch wrapper used by every partner/public-web request: scheme allowlist, DNS/IP public check on every hop, redirect validation/limit, response size/time cap, content-type limits. Reject private/localhost/metadata hosts at prospect creation.
- Partner outreach: send-time suppression/status re-check, cancellation of queued mail on opt-out/bounce, visible unsubscribe/privacy footer, signature-verified inbound replies, tracking-off/lawful-basis gate, documented data retention.

**Reliability:**

- DB-backed leases and idempotency for every scheduled worker; persisted run records and worker health; dead-letter/review; bounded retries with jitter and per-provider rate budgets; circuit breakers.
- Alert routing with ownership, dedupe, severity, runbook link and snooze; test simulated stale, revoked, schema-drift, upstream failure and queue-stall events.
- Backup/restore and migration rehearsal on empty/current/legacy copies; row-count and metric reconciliation before/after; rollback does not delete evidence.
- SLIs: source freshness, run success, evidence quality, coverage per channel, time-to-alert, dashboard latency, data-quality exceptions, cloud cost (LLM/exports) within budget caps.

**AI/ML governance:**

- AI remains advisory; source-grounded copy/research with claim→source links; no fabricated metrics or familiarity. Treat fetched web text as untrusted input: no tool execution, prompt-injection screening, structured extraction, human review for claims.
- Shadow mode and holdouts before promotion; guardrails for brand safety, sensitive attributes, protected classes, partner category exclusions and regional bias; calibration by segment; drift and feedback-loop monitoring; kill switch and model/policy versioning.
- Never use sensitive personal data to retrain; aggregate outcome learning only after lawful-basis/retention review.

---

## 11. Test, rollout and rollback strategy

**Test pyramid additions**

- **Unit/property:** availability evaluator (every reason code, DST, boundaries, overlapping buffers, proposals), canonical evidence queries (revisions/overlap/grain/additivity/duplicates), scoring (platform/age normalization), outcome state machine, domain independence, suppression, SSRF URL validation.
- **Integration with real writers:** public intake takeover/response leak/agency CC/re-application; booking break through API + service + DB; decision/application dual-write and reset; mandatory optimistic concurrency; GET planning copilot causes zero writes; cache invalidation across workspaces; social funnel `/l → /r/amplify → /listen → /go → subscribe`; `_refresh_social_metrics` → loop learner; rating sync → growth dashboard unchanged; connector partial failures; outbox suppression at send time; evidence verify/replace workflow.
- **Migration/recovery:** empty/current/legacy copies, rollback, backup/restore, reconciliation of counts/sums against immutable evidence.
- **Browser/E2E/a11y:** Reach brief and Explore; booking break message/waitlist; reschedule; admin-control visibility; keyboard/focus; 200% zoom; phone/tablet/desktop; reduced motion/high contrast.
- **Performance/load:** Reach brief p95, partner list pagination, action queue, amplification opportunity build, worker concurrency; SQLite lock latency.
- **Contract tests:** external provider payload fixtures and auth failure codes; schema drift quarantine.

**Rollout**

1. Characterization tests first; no refactor without pinning current correct behaviour (and explicitly changing tests that encode defects such as `utm_source=landing`).
2. Expand-only migrations → dual-write/backfill derived tables → shadow read → feature-flag new read/decision → canary → full enable. Never big-bang rewrite.
3. Freeze/disable loop writes before changing evidence inputs; run old and new calculations in shadow and reconcile before switching.
4. Every production-impacting change has a named rollback (flag off, previous read model, migration rollback/restore); backup/restore verified before applying.
5. Stop if data-quality alarms trigger: inflated totals, missing source, stale critical source, guardrail breach, spike in suppression/complaint/bounce, or unusual booking conflicts.

**Existing suite:** 1,267 passing locally is the floor. Each workstream must keep it green and add regression tests that fail on the pre-fix code. CI should gain the new contract/E2E/migration tests, not only unit coverage.

---

## 12. KPI targets and acceptance gates

Baselines do not exist in this repo; establish them in Week 1 from read-only production queries. Treat the targets below as planning commitments to calibrate after baseline, not promises.

| Area | Measure | Initial target (relative to Week-1 baseline) | Guardrail |
| --- | --- | --- | --- |
| Guest-entry security | Public guest data exposures / unverified CC injections / accepted-guest booking losses after re-application | 0 / 0 / 0 | Security regression tests pass; no private fields in public responses |
| Booking safety | Bookings on closed dates / overlaps | 0 / 0 | No slot shown that server rejects; zero conflicts in draw tests |
| Growth evidence | Active loops passing Closed-Loop Contract | 100% | No loop decision without evidence snapshot/owner/rollback |
| KPI trust | Headline numbers matching sponsor export and canonical definition | 100% | No "current" label from unrelated metric; no double-counted overlap/revision |
| Social measurement | Published posts with D7 and D28 outcome where platform allows | ≥90% by day 60 | Coverage gaps labeled, never zero-filled |
| Social performance | D7 engagement quality vs matched pre-change cohort | +20% relative within 8 weeks | No increase in complaints/unsubscribes; platform-specific analysis |
| SEO | Promoted URLs with deliberate canonical/index state; organic sessions to owned episode pages | 100% compliant; +20% qualified organic sessions in 90 days | No duplicate-content/cannibalization regression |
| Podcast growth | Matched-cohort D28 per-episode consumption (plays/downloads + depth) | +15% relative vs prior 8 comparable episodes | Return/completion not declining; no mixed-period totals |
| Reach UX | Time for 5 operators to find headline + next action | <60 seconds; ≥80% task success | Accessibility and mobile checks pass |
| Partner quality | Recommended prospects with 2 independent verified fresh sources | 100% | 0 `www`/subdomain bypasses; flagship only with explicit reach evidence |
| Partner outreach | Reply and meeting rates per confirmed send | +25% / +20% relative in 90 days | Bounce <2%; zero suppression violations; complaints monitored |
| Guest workflow | Median time to decision; intake completion; booking conversion | Time-to-decision <5 business days; completion +10 pts; booking +15% relative | No SLA gaming via low-quality auto-decisions |
| Operations | Critical failures with alert within one cycle; p95 Reach brief load | ≥95%; <2s (target to validate) | Alert noise controlled; errors persisted |

---

## 13. First ten working days

1. **Day 1:** Back up and verify restore of production DB; freeze autonomous growth-loop writes (or put them in alert-only mode); create a read-only baseline report (metric coverage, stale sources, KPI values, loop outputs, booking/reschedule audit for closed dates/overlaps, intake/agency/representative anomalies). Put a stop-ship flag on public intake rewriting existing guests/adding representatives until F-00 is fixed.
2. **Day 1–2:** Add failing regression tests for F-00 (intake takeover, response leak, agency CC, re-application), F-01 (all booking/reschedule paths) and F-02 (rating row zeroing dashboard); implement F-00 intake lockdown and F-02.
3. **Day 2–4:** Implement F-01 server-side availability policy for breaks/blackouts/proposals, atomic overlap+buffer checks, body cap/rate limit; update availability UI to use the policy.
4. **Day 3–5:** Fix F-04 Google error classification and per-channel isolation; add audit events; add tests for 500/timeout vs invalid_grant and multi-channel failure.
5. **Day 4–6:** Replace F-03 reach-loop query with canonical evidence snapshot query and idempotent writes; add lease and regression tests; disable write-only loops pending contract.
6. **Day 5–7:** Quick security/compliance containment: fail-closed dedicated tracking secrets, send-time partner suppression re-check/cancel queued partner mail on opt-out, remove auto-resubscribe/require confirmation, public endpoint rate limits/body caps, no PII in intake URLs.
7. **Day 6–8:** Fix F-05 writer/learner contract and actual-path integration test; make timing arms truthful or disable; unify slot-model writer; add revert API.
8. **Day 8–9:** Implement canonical signed visit token through the social funnel and add end-to-end test; fix host UTM source; decide/implement `/listen` canonical/indexing policy; add LinkedIn/X/Buffer eligibility/metrics.
9. **Day 7–10:** Start F-12: unify guest decision/application writes in one transaction; make optimistic concurrency mandatory; remove writes from the planning-copilot GET; align release/transcript automation defaults with governance; add cache-invalidation tests.
10. **Day 9–10:** Ship the first Reach brief information architecture prototype behind a flag (one headline, three actions, freshness strip, Explore drill-down); usability-test with five operators; publish Week-1 baseline and updated targets.
11. **Ongoing from Day 1:** Weekly risk review; no M2/M3 rollout without M1 exit gate.

---

## 14. Risks, trade-offs and non-goals

- **More autonomy before evidence quality would amplify errors.** Sequence is deliberate: safety/truth → measurement → experiments → autonomy.
- **Do not do a big-bang rewrite.** The admin foundation and 1,267 tests are valuable. Extract modules behind flags with characterization tests.
- **Do not trade privacy for attribution.** Signed tokens and first-party journey IDs should replace PII in URLs, not add more tracking.
- **Do not "fix" growth by posting more.** Volume caps and channel fit matter; more posts on weak channels can reduce reach and increase complaints.
- **External limits remain:** Spotify/Apple creator data requires authorized collectors; cross-platform unique people cannot be perfectly deduplicated; platforms change APIs; some metrics will be unavailable and must remain labeled.
- **Human approval remains a feature.** The goal is to make approval fast, informed and auditable, not to remove it from guest communication, calendar writes or publication.
- **SQLite is not the first bottleneck.** Fix query design, read models, and loop semantics first; revisit PostgreSQL only when the documented concurrency/backup/write-volume exit criteria are met.

---

## Appendix A — Primary evidence index

| Finding | Key evidence |
| --- | --- |
| F-00 Public intake | `web_interface.py:909-934, 7865-7877, 7910-7967, 798-822, 8073-8088, 8710-8721, 15977-15996, 17426-17460`; `database.py:452-485, 848-884, 886-944` |
| F-01 Booking | `web_interface.py:8710-8721, 9241-9245, 9291-9318, 9344-9483, 15999-16005`; `availability.js:97-114`; `database.py:1418-1427`; `booking.js:93-124, 481-483` |
| F-02 KPI zeroing | `growth_intelligence.py:928-957`; `public_ratings.py:17, 249-267` |
| F-03 Reach loop | `growth_loops.py:176-187, 210-223, 678-739`; `schema_manager.py:2244-2258`; `newsletter.py:1658-1698` |
| F-04 Google connector | `podcast_analytics_connectors.py:939-959, 985-1033, 1443-1491` |
| F-05 Dead/write-only loops | `web_interface.py:2862-2890`; `growth_loops.py:397-502, 741-888, 1075-1130`; `tests/test_growth_loops.py:199-247`; `content_amplification.py:1346-1399, 1670-1718, 2457-2473`; `scheduling_intelligence.py:411-432` |
| F-06 Social/SEO attribution | `social_funnel.py:59-73, 188-231, 396-416, 527-535, 605-609`; `web_interface.py:12742-12836, 12942-13004, 14581-14645, 17125-17144`; `social_engagement.py:30-36, 189-257`; `buffer_social.py:382-430, 558-566`; `content_amplification.py:1303-1306, 1531-1549, 1555-1740`; `tests/test_growth_automation.py:689` |
| F-07 Scoring/experiments | `web_interface.py:2753, 2862-2887`; `social_studio.py:656-700`; `social_engagement.py:717-732`; `growth_loops.py:436-594`; `content_amplification.py:2436-2450, 3059-3106` |
| F-08 Advisory/rollup | `podcast_advisory.py:55-101, 225-254`; `podcast_insights.py:158-208, 552-557, 771-862, 1114-1164, 1174-1241, 1468-1476, 1621-1684`; `podcast_source_monitor.py:140-172, 235-241`; `web_interface.py:3454-3504` |
| F-09 Reach UX | `insights.html:21-54`; `insights.js:281-311, 431-444, 509-523`; `growth_decision_intelligence.py:77-132`; `web_interface.py:17310-17331` |
| F-10 Partner evidence/scoring | `partner_intelligence.py:440-475, 729-805, 813-850, 1156-1230, 3050-3092, 4812-4870`; `partner_discovery.py:43-44, 147-190, 266-280, 786-806` |
| F-11 Partner outreach | `partner_intelligence.py:3268-3284, 3489-3514, 3622-3675, 3822-3936, 4958-5064`; `web_interface.py:12182-12205, 14722-14743`; `partners.js:114-115, 766-784, 829` |
| F-12 Guest workflow | `web_interface.py:707-731, 5141-5147, 5295-5698, 6140-6143, 6235-6264, 6836-6860, 7322-7349, 7895-7967, 8006-8057, 8279-8288, 11224-11257`; `database.py:954, 1471, 1870, 3172-3240`; `lifecycle.py:17-32`; `app.js:1312-1341`; `planning.js:1522-1553, 2669-2675, 3192-3225`; `operations.html:150-163`; `operations.js:747-767, 957-968, 1331-1341`; `rss_release_reconciliation.py:764-818` |
| F-13 Reliability | `social_analytics.py:99-106, 290-348, 351-383`; `social_engagement.py:90-97`; `social_funnel.py:59-73`; `newsletter.py:2614-2623`; `web_interface.py:1071-1087, 1948-1975, 3350-3388` |
| F-14 Maintainability | file sizes; `tests/test_growth_automation.py:689`; local tracked DB schema v47 vs code v83 |

---

*This document is an audit and implementation plan only. No application code, production data, outbound communication, calendar entries, or publications were changed.*
