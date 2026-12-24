"""Multiple gathered recipients get separate personalised drafts and outbox records."""

from __future__ import annotations

from pathlib import Path
import sqlite3

from guest_database_manager.database import GuestDatabase
from guest_database_manager.partner_intelligence import PartnerIntelligence


def _prospect_with_candidates(tmp_path: Path):
    intelligence = PartnerIntelligence(GuestDatabase(tmp_path / "multi-recipient.db"))
    prospect = intelligence.create_prospect({
        "organisation_name": "Hope Press",
        "website": "https://hope.example",
        "partner_type": "author_publisher",
        "research_summary": "Hope Press publishes resilience, purpose, faith and family resources for communities.",
    }, actor="tester")
    intelligence.add_evidence(prospect["id"], {
        "source_url": "https://hope.example/news", "source_title": "News",
        "fact_text": "Hope Press announced a new resilience and purpose book launch.",
    }, actor="tester")
    intelligence.add_evidence(prospect["id"], {
        "source_url": "https://publisher.example/releases", "source_title": "Release",
        "fact_text": "The publisher confirmed a new programme supporting personal growth, wellbeing and faith community.",
    }, actor="tester")
    with intelligence.database._connect() as conn:
        conn.execute(
            """INSERT INTO partner_contact_candidates
               (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                evidence_text, provider, verification_status)
               VALUES (?, 'Ava Stone', 'ava.stone@hope.example', 'Head of Partnerships', 'high',
                       'https://hope.example/team', 'The organisation publicly lists Ava Stone as Head of Partnerships on this page.',
                       'public_web', 'published')""",
            (prospect["id"],),
        )
        ava_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.execute(
            """INSERT INTO partner_contact_candidates
               (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                evidence_text, provider, verification_status)
               VALUES (?, 'Noah Reed', 'noah.reed@hope.example', 'Communications Director', 'high',
                       'https://hope.example/team', 'The organisation publicly lists Noah Reed as Communications Director on this page.',
                       'public_web', 'published')""",
            (prospect["id"],),
        )
        noah_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        conn.execute(
            """INSERT INTO partner_contact_candidates
               (prospect_id, contact_name, contact_email, role_title, confidence, source_url,
                evidence_text, provider, verification_status)
               VALUES (?, '', 'partnerships@hope.example', 'Corporate partnerships team', 'high',
                       'https://hope.example/contact', 'The organisation publicly lists partnerships@hope.example as a corporate partnerships team contact.',
                       'public_web', 'published')""",
            (prospect["id"],),
        )
        conn.commit()
    intelligence.analyze_fit(prospect["id"], actor="tester")
    return intelligence, prospect["id"], ava_id, noah_id


def test_multiple_recipient_candidates_get_individual_drafts_and_outbox(tmp_path: Path):
    intelligence, prospect_id, ava_id, noah_id = _prospect_with_candidates(tmp_path)
    drafted = intelligence.draft_pitch_for_recipients(
        prospect_id, actor="editor", candidate_ids=[ava_id, noah_id],
        preferences={"template_id": "editorial_conversation", "tone": "warm"},
    )
    active = [draft for draft in drafted["drafts"] if draft["status"] == "draft"]
    assert {draft["recipient_email"] for draft in active} == {"ava.stone@hope.example", "noah.reed@hope.example"}
    ava_drafts = [draft for draft in active if draft["recipient_email"] == "ava.stone@hope.example"]
    noah_drafts = [draft for draft in active if draft["recipient_email"] == "noah.reed@hope.example"]
    assert len(ava_drafts) == 3 and len(noah_drafts) == 3
    assert all(draft["recipient_name"] == "Ava Stone" for draft in ava_drafts)
    assert all(draft["recipient_name"] == "Noah Reed" for draft in noah_drafts)
    assert all("Hello Ava Stone," in draft["body"] for draft in ava_drafts)
    assert all("Hello Noah Reed," in draft["body"] for draft in noah_drafts)
    assert all("ava.stone@hope.example" not in draft["body"] for draft in ava_drafts)
    assert drafted["recipient_draft_batch"]["errors"] == []

    ava_draft = ava_drafts[0]
    noah_draft = noah_drafts[0]
    intelligence.select_draft(ava_draft["id"], actor="editor")
    intelligence.review_draft(ava_draft["id"], "approved", actor="editor")
    ava_queued = intelligence.queue_approved_draft(ava_draft["id"], actor="editor")
    ava_outbox_id = next(draft["outbox_id"] for draft in ava_queued["drafts"] if draft["id"] == ava_draft["id"])
    assert ava_outbox_id

    # Working on Noah's draft does not retire or overwrite Ava's approved outreach.
    intelligence.select_draft(noah_draft["id"], actor="editor")
    intelligence.review_draft(noah_draft["id"], "approved", actor="editor")
    ava_after = next(draft for draft in intelligence.get_prospect(prospect_id)["drafts"] if draft["id"] == ava_draft["id"])
    assert ava_after["status"] == "approved"
    assert ava_after["outbox_id"] == ava_outbox_id
    noah_queued = intelligence.queue_approved_draft(noah_draft["id"], actor="editor")
    noah_outbox_id = next(draft["outbox_id"] for draft in noah_queued["drafts"] if draft["id"] == noah_draft["id"])
    assert noah_outbox_id and noah_outbox_id != ava_outbox_id

    with intelligence.database._connect() as conn:
        conn.row_factory = sqlite3.Row
        rows = {
            int(row["id"]): dict(row)
            for row in conn.execute(
                "SELECT id, sent_to, subject, body FROM email_outbox WHERE id IN (?, ?)",
                (ava_outbox_id, noah_outbox_id),
            ).fetchall()
        }
    assert rows[ava_outbox_id]["sent_to"] == "ava.stone@hope.example"
    assert rows[noah_outbox_id]["sent_to"] == "noah.reed@hope.example"
    assert "Hello Ava Stone," in rows[ava_outbox_id]["body"]
    assert "Hello Noah Reed," in rows[noah_outbox_id]["body"]

    refreshed = intelligence.get_prospect(prospect_id)
    recipients = {item["recipient_email"]: item for item in refreshed["outreach_recipients"]}
    assert set(recipients) >= {"ava.stone@hope.example", "noah.reed@hope.example"}
    assert recipients["ava.stone@hope.example"]["outbox"]["sent_to"] == "ava.stone@hope.example"
    assert recipients["noah.reed@hope.example"]["outbox"]["sent_to"] == "noah.reed@hope.example"
    preview = intelligence.preview_outreach_html(noah_draft["id"])
    assert preview["contact_name"] == "Noah Reed"
    assert preview["contact_email"] == "noah.reed@hope.example"


def test_opt_out_reply_and_bounce_are_scoped_to_the_individual_recipient(tmp_path: Path):
    intelligence, prospect_id, ava_id, noah_id = _prospect_with_candidates(tmp_path)
    drafted = intelligence.draft_pitch_for_recipients(
        prospect_id, actor="editor", candidate_ids=[ava_id, noah_id],
        preferences={"template_id": "editorial_conversation", "tone": "warm"},
    )
    active = [draft for draft in drafted["drafts"] if draft["status"] == "draft"]
    ava_draft = next(draft for draft in active if draft["recipient_email"] == "ava.stone@hope.example")
    noah_draft = next(draft for draft in active if draft["recipient_email"] == "noah.reed@hope.example")
    intelligence.select_draft(ava_draft["id"], actor="editor")
    intelligence.review_draft(ava_draft["id"], "approved", actor="editor")
    queued = intelligence.queue_approved_draft(ava_draft["id"], actor="editor")
    ava_outbox = next(draft["outbox_id"] for draft in queued["drafts"] if draft["id"] == ava_draft["id"])

    opt_out = intelligence.record_opt_out(ava_draft["id"], ava_outbox)
    assert opt_out == {"recorded": True, "already_opted_out": False}
    with intelligence.database._connect() as conn:
        conn.row_factory = sqlite3.Row
        suppressed = {
            row["normalized_contact"]
            for row in conn.execute("SELECT normalized_contact FROM partner_suppressions").fetchall()
        }
    assert "ava.stone@hope.example" in suppressed
    assert "noah.reed@hope.example" not in suppressed

    # Noah can still receive his own separate pitch after Ava opts out.
    intelligence.select_draft(noah_draft["id"], actor="editor")
    intelligence.review_draft(noah_draft["id"], "approved", actor="editor")
    noah_queued = intelligence.queue_approved_draft(noah_draft["id"], actor="editor")
    noah_outbox = next(draft["outbox_id"] for draft in noah_queued["drafts"] if draft["id"] == noah_draft["id"])
    assert noah_outbox != ava_outbox

    with intelligence.database._connect() as conn:
        conn.execute("UPDATE email_outbox SET status = 'sent', sent_at = CURRENT_TIMESTAMP, provider_message_id = 'msg-noah' WHERE id = ?", (noah_outbox,))
        conn.commit()
    reply = intelligence.process_inbound_message({
        "from": "Noah Reed <noah.reed@hope.example>", "subject": "Re: A conversation with Hope Press",
        "message_id": "reply-noah-1", "text": "Happy to talk.",
    })
    assert reply["matched"] is True and reply["outcome"] == "replied"
    with intelligence.database._connect() as conn:
        conn.row_factory = sqlite3.Row
        outcome = conn.execute(
            "SELECT pitch_draft_id, outcome FROM partner_outreach_outcomes WHERE outcome = 'replied' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert outcome["pitch_draft_id"] == noah_draft["id"]

    bounced = intelligence.handle_delivery_failure(
        provider_message_id="msg-noah", event_type="email.bounced",
        recipient="noah.reed@hope.example", detail="550 mailbox unavailable",
    )
    assert bounced["partner_matched"] is True
    assert bounced["partner_suppressed"] is True
    with intelligence.database._connect() as conn:
        conn.row_factory = sqlite3.Row
        suppressed = {
            row["normalized_contact"]
            for row in conn.execute("SELECT normalized_contact FROM partner_suppressions").fetchall()
        }
    assert "noah.reed@hope.example" in suppressed


def test_partner_ui_exposes_multi_recipient_workflow_controls():
    static = Path(__file__).resolve().parents[1] / "src" / "guest_database_manager" / "static"
    partners_js = (static / "partners.js").read_text(encoding="utf-8")
    workflow_js = (static / "partners-workflow.js").read_text(encoding="utf-8")
    assert "data-draft-candidate" in partners_js
    assert "data-draft-all-recipients" in partners_js
    assert "/draft-recipients" in partners_js
    assert "recipient-picker" in partners_js
    assert "recipient-draft-group" in partners_js
    assert "pendingRecipientDrafts" in workflow_js


def test_partner_page_progress_and_calm_workspace_markers():
    static = Path(__file__).resolve().parents[1] / "src" / "guest_database_manager" / "static"
    html = (static / "partners.html").read_text(encoding="utf-8")
    partners_js = (static / "partners.js").read_text(encoding="utf-8")
    workflow_js = (static / "partners-workflow.js").read_text(encoding="utf-8")
    assert "partner-page-simple" in html
    assert "partner-progress" in partners_js
    assert "progressHtmlFor" in partners_js
    assert "const progressFor" in workflow_js
    assert "scrollIntoView" not in partners_js
    assert "Step ${escape(progress.currentStep)} of ${escape(progress.totalSteps)}" in partners_js
