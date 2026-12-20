"""Catalog reconciliation and metadata hygiene for the podcast back catalogue."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from difflib import SequenceMatcher
import html
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from guest_database_manager.db_connection import connect_database

CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Parenting", ("parenting", "parent", "children", "child", "kids", "raising kids", "family")),
    ("Health", ("health", "sleep", "circadian", "tired", "fatigue", "burnout", "pain", "muscle", "stretching", "nutrition", "wellness", "wellbeing", "anxiety", "depression", "healing", "medical", "body")),
    ("Finance", ("money", "wealth", "invest", "investor", "finance", "financial", "retirement", "surplus funds", "stewardship", "budget", "savings")),
    ("Business", ("business", "entrepreneur", "leadership", "leader", "ceo", "founder", "startup", "real estate", "marketing", "organisation", "organization", "company")),
    ("Career", ("career", "job", "workplace", "interview", "resume", "promotion", "professional")),
    ("Relationship", ("relationship", "love", "marriage", "dating", "friendship", "communication", "belonging")),
    ("Spirituality", ("faith", "spirit", "spiritual", "prayer", "god", "bible", "biblical", "soul", "sacred", "divine", "church", "worship", "purpose")),
    ("Personal Development", ("confidence", "success", "identity", "habit", "mindset", "growth", "resilience", "self", "motivation", "procrastination", "fear", "stuck", "change", "life")),
)

PLACEHOLDER_TITLE_RE = re.compile(r"^(soulful conversation with|conversation with)\b", re.I)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _clean_spaces(value: Any) -> str:
    return " ".join(_text(value).split())


def normalize_title(value: Any) -> str:
    text = html.unescape(_text(value)).casefold()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _parse_date(value: Any) -> Optional[datetime]:
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _date_distance(first: Any, second: Any) -> Optional[int]:
    left, right = _parse_date(first), _parse_date(second)
    if not left or not right:
        return None
    return abs((left.date() - right.date()).days)


def category_suggestion(*parts: Any) -> Tuple[str, int, List[str]]:
    """Return (category, score, matched keywords) using conservative keywords."""
    text = " ".join(_text(part) for part in parts if _text(part)).casefold()
    if not text:
        return "", 0, []
    ranked: list[tuple[int, str, list[str]]] = []
    for category, keywords in CATEGORY_RULES:
        hits = [word for word in keywords if re.search(rf"\b{re.escape(word)}\b", text)]
        if hits:
            ranked.append((len(hits), category, hits))
    if not ranked:
        return "", 0, []
    ranked.sort(key=lambda item: (-item[0], CATEGORY_RULES.index(next(rule for rule in CATEGORY_RULES if rule[0] == item[1]))))
    score, category, hits = ranked[0]
    if len(ranked) > 1 and ranked[1][0] == score:
        # Avoid guessing when two categories have the same evidence.
        return "", score, hits
    return category, score, hits


def meaningful_published_title(episode: Dict[str, Any], rss_title: str = "") -> str:
    """Pick a safe published title, preferring canonical RSS over placeholders."""
    if _text(rss_title):
        return _clean_spaces(rss_title)
    current = _text(episode.get("published_title"))
    if current:
        return _clean_spaces(current)
    guest = normalize_title(episode.get("guest_name"))
    for key in ("episode_title", "working_title"):
        candidate = _clean_spaces(episode.get(key))
        if not candidate or PLACEHOLDER_TITLE_RE.match(candidate):
            continue
        if normalize_title(candidate) in {normalize_title(episode.get("guest_name")), normalize_title(episode.get("guest_name")) + " and tobi ojekunle"}:
            continue
        if guest and normalize_title(candidate) == guest:
            continue
        return candidate
    return ""


def parse_guest_from_title(title: str) -> str:
    """Extract a guest name from an RSS title when explicitly stated; otherwise Mirror Talk."""
    text = _clean_spaces(title)
    match = re.search(r"\((?:with|featuring)\s+([^()]{2,90})\)\s*$", text, re.I)
    if not match:
        match = re.search(r"\s(?:with|featuring)\s+([A-Z][^:–—|()]{1,70})$", text)
    if match:
        guest = _clean_spaces(match.group(1)).strip(" ,.-")
        if len(guest.split()) <= 8:
            return guest
    return "Mirror Talk"


class PodcastCatalogManager:
    """Audit and safely reconcile RSS catalog items against episode records."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def load(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[int, dict[str, Any]]]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rss = [dict(row) for row in conn.execute(
                """SELECT id, item_key, title, normalized_title, published_at, link,
                          enclosure_url, description, duration_seconds, artwork_url,
                          season_number, episode_number, feed_position
                   FROM rss_feed_items ORDER BY published_at, id"""
            ).fetchall()]
            episodes = [dict(row) for row in conn.execute(
                """SELECT id, guest_name, episode_title, working_title, published_title,
                          release_date, release_status, category, public_episode_url,
                          show_notes_url, rss_artwork_url, published_description
                   FROM episodes ORDER BY release_date DESC, id DESC"""
            ).fetchall()]
            links = {
                int(row["rss_item_id"]): dict(row)
                for row in conn.execute(
                    "SELECT rss_item_id, episode_id, status, reason FROM rss_release_reconciliations"
                ).fetchall()
            }
        return rss, episodes, links

    def report(self) -> Dict[str, Any]:
        rss, episodes, links = self.load()
        title_index: dict[str, list[dict[str, Any]]] = {}
        for episode in episodes:
            for field in ("published_title", "episode_title", "working_title"):
                key = normalize_title(episode.get(field))
                if key:
                    title_index.setdefault(key, []).append(episode)
        episodes_by_date = []
        for episode in episodes:
            parsed = _parse_date(episode.get("release_date"))
            if parsed:
                episodes_by_date.append((parsed.date(), episode))
        linked_items = 0
        matched: list[dict[str, Any]] = []
        rss_only: list[dict[str, Any]] = []
        for item in rss:
            link = links.get(int(item["id"]))
            if link and link.get("status") == "auto_linked" and link.get("episode_id"):
                linked_items += 1
                continue
            normalized = normalize_title(item.get("title"))
            candidates = title_index.get(normalized, [])
            method = "exact_title"
            if not candidates:
                item_date = _parse_date(item.get("published_at"))
                guest_candidates = []
                for episode in episodes:
                    guest = normalize_title(episode.get("guest_name"))
                    if len(guest.split()) < 2 or f" {guest} " not in f" {normalized} ":
                        continue
                    if item_date and episode.get("release_date"):
                        distance = _date_distance(item.get("published_at"), episode.get("release_date"))
                        if distance is not None and distance <= 14:
                            guest_candidates.append((distance, episode))
                if guest_candidates:
                    guest_candidates.sort(key=lambda pair: (pair[0], int(pair[1]["id"])))
                    best = guest_candidates[0]
                    if len(guest_candidates) == 1 or guest_candidates[0][0] < guest_candidates[1][0]:
                        candidates = [best[1]]
                        method = "guest_name_date"
            if not candidates and normalized:
                scored = []
                for episode in episodes:
                    for field in ("published_title", "episode_title", "working_title"):
                        candidate = normalize_title(episode.get(field))
                        if candidate:
                            ratio = SequenceMatcher(None, normalized, candidate).ratio()
                            if ratio >= 0.9:
                                scored.append((ratio, episode))
                                break
                scored.sort(key=lambda pair: -pair[0])
                if scored and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05):
                    candidates = [scored[0][1]]
                    method = "strong_title"
            if candidates:
                ranked = sorted(
                    candidates,
                    key=lambda episode: (
                        0 if str(episode.get("release_status") or "").lower() == "released" else 1,
                        _date_distance(item.get("published_at"), episode.get("release_date")) or 999,
                        -int(episode.get("id") or 0),
                    ),
                )
                matched.append({
                    "rss_item_id": int(item["id"]), "title": item.get("title"),
                    "published_at": item.get("published_at"), "episode_id": int(ranked[0]["id"]),
                    "episode_title": ranked[0].get("published_title") or ranked[0].get("episode_title"),
                    "match_method": method, "candidate_count": len(candidates),
                })
            else:
                rss_only.append({
                    "rss_item_id": int(item["id"]), "title": item.get("title"),
                    "published_at": item.get("published_at"), "link": item.get("link"),
                })
        matched_episode_ids = {
            int(item["episode_id"]) for item in matched
        } | {
            int(link["episode_id"]) for link in links.values()
            if link.get("status") == "auto_linked" and link.get("episode_id")
        }
        released = [
            episode for episode in episodes
            if str(episode.get("release_status") or "").lower() == "released"
        ]
        legacy_unlinked = [
            {
                "episode_id": int(episode["id"]),
                "title": episode.get("published_title") or episode.get("episode_title"),
                "release_date": str(episode.get("release_date") or "")[:10],
                "guest_name": episode.get("guest_name"),
            }
            for episode in released
            if int(episode["id"]) not in matched_episode_ids
        ]
        title_counts = Counter(normalize_title(item.get("title")) for item in rss_only)
        duplicate_titles = [
            {"title": title, "rss_items": count}
            for title, count in title_counts.items() if title and count > 1
        ]
        return {
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "rss_items": len(rss),
            "released_episodes": len(released),
            "all_episodes": len(episodes),
            "linked_auto": linked_items,
            "matched_existing_pending_link": len(matched),
            "rss_only_missing": len(rss_only),
            "legacy_released_unlinked": len(legacy_unlinked),
            "reconciliation_statuses": dict(Counter(str(link.get("status") or "") for link in links.values())),
            "duplicate_rss_titles": duplicate_titles[:20],
            "matched_existing": matched[:200],
            "missing_from_system": rss_only[:200],
            "legacy_unlinked": legacy_unlinked[:200],
            "note": (
                "RSS is the public catalogue. Missing items are older or solo feed episodes not yet "
                "represented in the episode database; legacy unlinked rows are system releases that "
                "do not have a public RSS twin (often duplicates or pre-feed records)."
            ),
        }

    def reconcile(self, *, actor: str = "catalog-reconciliation") -> Dict[str, Any]:
        """Link safe existing matches and import missing RSS-only episodes as released."""
        report = self.report()
        rss, episodes, links = self.load()
        rss_by_id = {int(item["id"]): item for item in rss}
        from guest_database_manager.database import GuestDatabase

        database = GuestDatabase(self.db_path)
        imported = 0
        linked = 0
        duplicates_linked = 0
        errors: list[dict[str, Any]] = []
        imported_by_title: dict[str, int] = {}
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

        for match in report["matched_existing"]:
            rss_item = rss_by_id.get(int(match["rss_item_id"]))
            if not rss_item:
                continue
            episode_id = int(match["episode_id"])
            try:
                with connect_database(self.db_path) as conn:
                    conn.execute(
                        """INSERT INTO rss_release_reconciliations
                           (rss_item_id, episode_id, status, match_method, confidence, reason, evidence_json, actor)
                           VALUES (?, ?, 'auto_linked', ?, 0.99, ?, ?, ?)
                           ON CONFLICT(rss_item_id) DO UPDATE SET
                             episode_id=excluded.episode_id, status='auto_linked',
                             match_method=excluded.match_method, confidence=excluded.confidence,
                             reason=excluded.reason, evidence_json=excluded.evidence_json,
                             actor=excluded.actor, updated_at=CURRENT_TIMESTAMP""",
                        (
                            int(rss_item["id"]), episode_id,
                            str(match.get("match_method") or "catalog_reconciliation"),
                            "Catalog reconciliation matched this public RSS item to one episode.",
                            f'{{"candidates": {int(match.get("candidate_count") or 1)}}}',
                            actor,
                        ),
                    )
                    conn.commit()
                try:
                    database.confirm_episode_release_from_rss(
                        episode_id,
                        published_title=str(rss_item.get("title") or ""),
                        published_at=str(rss_item.get("published_at") or ""),
                        published_description=str(rss_item.get("description") or ""),
                        public_episode_url=str(rss_item.get("link") or ""),
                        audio_enclosure_url=str(rss_item.get("enclosure_url") or ""),
                        duration_seconds=rss_item.get("duration_seconds"),
                        artwork_url=str(rss_item.get("artwork_url") or ""),
                        season_number=rss_item.get("season_number"),
                        episode_number=rss_item.get("episode_number"),
                        feed_position=int(rss_item.get("feed_position") or 0),
                        actor=actor,
                        correlation_id=f"rss-catalog:{rss_item.get('item_key') or rss_item.get('id')}",
                    )
                except Exception:
                    # Linking is the important step; metadata sync can be retried later.
                    pass
                linked += 1
            except Exception as exc:
                errors.append({"rss_item_id": int(rss_item["id"]), "error": type(exc).__name__})

        for item in report["missing_from_system"]:
            rss_item = rss_by_id.get(int(item["rss_item_id"]))
            if not rss_item:
                continue
            title = _clean_spaces(rss_item.get("title"))
            normalized = normalize_title(title)
            if normalized in imported_by_title:
                episode_id = imported_by_title[normalized]
                with connect_database(self.db_path) as conn:
                    conn.execute(
                        """INSERT INTO rss_release_reconciliations
                           (rss_item_id, episode_id, status, match_method, confidence, reason, evidence_json, actor)
                           VALUES (?, ?, 'auto_linked', 'duplicate_feed_title', 0.9, ?, '{}', ?)
                           ON CONFLICT(rss_item_id) DO UPDATE SET
                             episode_id=excluded.episode_id, status='auto_linked',
                             match_method=excluded.match_method, confidence=excluded.confidence,
                             reason=excluded.reason, actor=excluded.actor, updated_at=CURRENT_TIMESTAMP""",
                        (int(rss_item["id"]), episode_id, "Duplicate feed title mapped to the same catalog episode.", actor),
                    )
                    conn.commit()
                duplicates_linked += 1
                continue
            guest = parse_guest_from_title(title)
            category, score, _hits = category_suggestion(title, rss_item.get("description"))
            try:
                episode_id, action = database.upsert_episode({
                    "guest_name": guest[:200],
                    "episode_title": title[:300],
                    "working_title": title[:300],
                    "published_title": title[:300],
                    "topic": title[:300],
                    "category": category if score >= 1 else "",
                    "release_date": str(rss_item.get("published_at") or ""),
                    "release_status": "released",
                    "production_status": "released",
                    "promotion_status": "unknown",
                    "source_type": "podcast_rss",
                    "actor": actor,
                    "source": "catalog_reconciliation",
                    "reason": "Imported missing public RSS episode into the catalogue.",
                })
                try:
                    database.confirm_episode_release_from_rss(
                        episode_id,
                        published_title=str(rss_item.get("title") or ""),
                        published_at=str(rss_item.get("published_at") or ""),
                        published_description=str(rss_item.get("description") or ""),
                        public_episode_url=str(rss_item.get("link") or ""),
                        audio_enclosure_url=str(rss_item.get("enclosure_url") or ""),
                        duration_seconds=rss_item.get("duration_seconds"),
                        artwork_url=str(rss_item.get("artwork_url") or ""),
                        season_number=rss_item.get("season_number"),
                        episode_number=rss_item.get("episode_number"),
                        feed_position=int(rss_item.get("feed_position") or 0),
                        actor=actor,
                        correlation_id=f"rss-catalog:{rss_item.get('item_key') or rss_item.get('id')}",
                    )
                except Exception:
                    pass
                with connect_database(self.db_path) as conn:
                    conn.execute(
                        """INSERT INTO rss_release_reconciliations
                           (rss_item_id, episode_id, status, match_method, confidence, reason, evidence_json, actor)
                           VALUES (?, ?, 'auto_linked', 'catalog_import', 1.0, ?, '{}', ?)
                           ON CONFLICT(rss_item_id) DO UPDATE SET
                             episode_id=excluded.episode_id, status='auto_linked',
                             match_method=excluded.match_method, confidence=excluded.confidence,
                             reason=excluded.reason, actor=excluded.actor, updated_at=CURRENT_TIMESTAMP""",
                        (int(rss_item["id"]), episode_id, "Imported missing public RSS episode into the catalogue.", actor),
                    )
                    conn.commit()
                imported_by_title[normalized] = episode_id
                imported += 1
            except Exception as exc:
                errors.append({"rss_item_id": int(rss_item["id"]), "error": type(exc).__name__})

        summary = {
            "generated_at": now, "actor": actor,
            "rss_items": report["rss_items"],
            "linked_existing": linked,
            "duplicates_linked": duplicates_linked,
            "imported_from_rss": imported,
            "errors": errors[:50],
            "error_count": len(errors),
        }
        return summary


class MetadataHygiene:
    """Report and apply safe metadata fixes without guessing sensitive fields."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def report(self) -> Dict[str, Any]:
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [dict(row) for row in conn.execute(
                """SELECT id, guest_name, episode_title, working_title, published_title,
                          release_date, release_status, category, published_description,
                          rss_artwork_url, show_notes_url
                   FROM episodes"""
            ).fetchall()]
        released = [
            row for row in rows
            if str(row.get("release_status") or "").lower() == "released"
        ]
        suggestions = []
        for row in released:
            if _text(row.get("category")):
                continue
            category, score, hits = category_suggestion(
                row.get("published_title"), row.get("episode_title"), row.get("working_title"),
                row.get("published_description"),
            )
            suggestions.append({
                "episode_id": int(row["id"]),
                "title": row.get("published_title") or row.get("episode_title"),
                "suggested_category": category,
                "score": score,
                "matched_keywords": hits,
            })
        missing = lambda key: [row for row in released if not _text(row.get(key))]
        return {
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "released_episodes": len(released),
            "missing_category": len(missing("category")),
            "missing_published_title": len(missing("published_title")),
            "missing_show_notes_url": len(missing("show_notes_url")),
            "missing_rss_artwork_url": len(missing("rss_artwork_url")),
            "category_suggestions": suggestions,
            "actionable_category_suggestions": [
                item for item in suggestions if item["suggested_category"] and item["score"] >= 1
            ],
        }

    def apply_safe_fixes(self, *, actor: str = "metadata-audit") -> Dict[str, Any]:
        fixes: list[dict[str, Any]] = []
        with connect_database(self.db_path) as conn:
            conn.row_factory = __import__("sqlite3").Row
            rows = [dict(row) for row in conn.execute(
                """SELECT id, guest_name, episode_title, working_title, published_title,
                          release_date, release_status, category, published_description
                   FROM episodes WHERE lower(coalesce(release_status,''))='released'"""
            ).fetchall()]
            for row in rows:
                updates: dict[str, Any] = {}
                if not _text(row.get("published_title")):
                    title = meaningful_published_title(row)
                    if title:
                        updates["published_title"] = title
                if not _text(row.get("category")):
                    category, score, hits = category_suggestion(
                        row.get("published_title"), row.get("episode_title"),
                        row.get("working_title"), row.get("published_description"),
                    )
                    if category and score >= 1:
                        updates["category"] = category
                guest_name = _text(row.get("guest_name"))
                if (
                    guest_name and guest_name == guest_name.upper()
                    and len(guest_name.split()) >= 2
                    and any(character.isalpha() for character in guest_name)
                ):
                    updates["guest_name"] = " ".join(part.capitalize() for part in guest_name.split())
                if not updates:
                    continue
                assignments = ", ".join(f"{key} = ?" for key in updates)
                conn.execute(
                    f"UPDATE episodes SET {assignments}, row_version = row_version + 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (*updates.values(), int(row["id"])),
                )
                fixes.append({"episode_id": int(row["id"]), **updates})
            conn.commit()
            if fixes:
                try:
                    conn.execute(
                        """INSERT INTO audit_events
                           (entity_type, entity_id, event_type, actor, source, before_json, after_json)
                           VALUES ('podcast_catalog', 'metadata', 'metadata_safe_fixes', ?, 'metadata_hygiene', '{}', ?)""",
                        (actor[:80], __import__("json").dumps({"fixes": fixes}, ensure_ascii=False)),
                    )
                    conn.commit()
                except Exception:
                    pass
        return {"fixed": len(fixes), "fixes": fixes[:200], "actor": actor}
