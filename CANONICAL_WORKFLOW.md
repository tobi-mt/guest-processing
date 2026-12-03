# Canonical Guest-to-Publication Workflow

This document defines the operating model shared by Dashboard, Operations, and Planning. Persisted lifecycle fields remain authoritative; pages consume a read-only workflow projection and never advance state while rendering.

## State sequence

1. **Review** — a submitted guest needs a human decision.
2. **Needs information** — the team is waiting for a guest response.
3. **Accepted** — the next task is scheduling; guest identity is carried into Operations.
4. **Interview scheduled** — confirmation and preparation happen in Operations.
5. **Interview completed** — one explicit action completes the interview and creates or refreshes its episode.
6. **Production** — editing, transcript, assets, and editorial metadata live in Planning.
7. **Ready to schedule** — production and promotion are both ready.
8. **Scheduled release** — release date, readiness, and guest heads-up are verified.
9. **Released** — publication and follow-up are reviewed.
10. **Closed** — declined, withdrawn, cancelled, or retired work remains auditable.

## Automation rules

- Identity is copied forward by stable `guest_id` and `interview_id`; name or email matching is only a guarded fallback.
- Interview title defaults from the guest name. Guest email is inherited from the linked guest when absent.
- Episode handoff inherits guest identity, interview/recording date, owner, title, website, notes, and provenance.
- Creating or refreshing an episode is idempotent by `interview_id`; it never creates a second episode for the same interview.
- A read may calculate a stage or next action but must never persist lifecycle state.
- Communication, calendar reconciliation, release publication, destructive actions, and disposition remain explicitly approved.
- Lifecycle status changes are action-driven. Metadata forms do not require operators to understand internal status combinations.
- Every material transition keeps optimistic concurrency, actor/source/reason, correlation ID, and audit history.

## Workspace ownership

- **Dashboard:** intake evidence, human approval, and exceptions. It ends when the guest is ready to book.
- **Operations:** booking, confirmation, preparation, completion, and the explicit handoff to production.
- **Planning:** production readiness, release scheduling, publication confirmation, and post-release follow-up.

Each record exposes one primary next action. Secondary, recovery, communication, and administrative actions stay behind progressive disclosure.

## State-by-state audit

| State | User decision | System-derived data | Primary action | Guardrail |
| --- | --- | --- | --- | --- |
| Review | Accept, request information, decline, or skip | Intake age, SLA, evidence summary, likely owner | Review application | AI remains advisory; the decision is human |
| Needs information | Decide whether the response is sufficient | Latest application and request history | Review requested information | No automatic acceptance |
| Accepted | Choose an interview time or send the booking path | Guest ID, name, email, owner, timezone, suggested title | Schedule interview | Calendar and communication remain explicit |
| Interview scheduled | Confirm and prepare | Linked guest, title, timezones, calendar state, confirmation SLA | Confirm booking or prepare interview | Sending and calendar writes require review |
| Interview completed | Confirm the recording is complete | Interview date, owner, guest identity, notes, provenance | Complete & create episode | Handoff is idempotent by interview ID |
| Production | Edit content and complete assets | Working title suggestion, recording date, priority, governance version | Advance production or complete assets | Transcript sync is previewed and approved |
| Ready to schedule | Choose a release slot | Readiness, next open slot, sequence number | Schedule episode | Readiness override requires a reason |
| Scheduled release | Verify the plan and guest notice | Release timing, heads-up status, conflicts | Verify release or confirm publication | Publication is never inferred from time alone |
| Released | Confirm follow-up | Published title, release evidence, delivery history | Review post-release workflow | Working and published titles remain separate |
| Closed | Recover only when explicitly intended | Audit history and closure reason | Reschedule/reopen or review history | Closed records stay out of the normal action queue; destructive removal stays separate and confirmed |

## Field ownership

| Record | Ask the operator | Autofill or derive | Keep out of the routine form |
| --- | --- | --- | --- |
| Guest | Name; email when available; editorial evidence when manually entered | Intake source, decision state, SLA, downstream stage | Import, identity merge, deletion, AI artifact management |
| Interview | Guest and scheduled time | Stable guest ID, email, title, owner, host timezone, guest timezone, initial statuses | Calendar IDs, reminder internals, lifecycle status selectors |
| Episode | Working title and editorial facts that cannot be inferred | Guest/interview IDs, dates, owner, provenance, initial production/promotion state, sequence suggestion, policy version | Governance exceptions, legacy repair fields, publication metadata until relevant |

## Recovery and failure behavior

- Concurrent saves return the current row version and keep the operator draft available for review.
- A failed handoff can be retried safely because the episode is resolved by `interview_id`.
- A booking whose scheduled time has passed is presented as completion work, but the read does not mark it completed.
- Release-slot conflicts stop the write and return the occupied slot; they never silently move another episode.
- Changing a scheduled episode invalidates stale approved guest notices through the outbox audit path.
- Missing identity links fall back conservatively and never merge records by episode number or shared agency email alone.
