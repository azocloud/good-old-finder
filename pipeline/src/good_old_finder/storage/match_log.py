"""Local-only SQLite WAL audit log for per-game matching diagnostics."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from good_old_finder.models import (
    GogCatalogItem,
    MatchDecision,
    ScoredCandidate,
    VerifierScore,
    utc_now_iso,
)
from good_old_finder.storage.store import assert_no_forbidden_keys

DEFAULT_MATCH_LOG_FILENAME = "match_log.sqlite3"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS match_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    logged_at TEXT NOT NULL,
    run_type TEXT NOT NULL,
    gog_id TEXT NOT NULL,
    gog_title TEXT NOT NULL,
    gog_url TEXT NOT NULL,
    search_mode TEXT NOT NULL,
    placement TEXT NOT NULL,
    matched INTEGER NOT NULL,
    match_tier TEXT NOT NULL,
    steam_appid INTEGER,
    combined_score REAL NOT NULL,
    decision_band TEXT,
    decision_verified INTEGER NOT NULL,
    decision_model TEXT,
    decision_confidence REAL,
    manual_status TEXT,
    next_check_at TEXT,
    reason TEXT NOT NULL,
    candidate_count INTEGER NOT NULL,
    duration_ms REAL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_match_logs_gog_id ON match_logs(gog_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_match_logs_steam_appid ON match_logs(steam_appid, id DESC);
CREATE INDEX IF NOT EXISTS idx_match_logs_placement ON match_logs(placement, id DESC);
"""


def _resolve_placement(decision: MatchDecision, manual_status: str | None) -> str:
    if manual_status == "excluded":
        return "excluded"
    if manual_status == "matched" or decision.match_tier == "primary" or decision.matched:
        return "steam_to_gog"
    if decision.match_tier == "potential":
        return "steam_to_gog_potential"
    return "unmatched_gog"


def _serialize_verifiers(verifier_scores: dict[str, VerifierScore]) -> list[dict[str, Any]]:
    """Serialize verifier map as a list of dicts to avoid forbidden dict-key names."""
    return [
        {
            "name": vs.name or key,
            "score": round(float(vs.score), 4),
            "available": bool(vs.available),
            "details": vs.details,
        }
        for key, vs in verifier_scores.items()
    ]


def _serialize_candidate(cand: ScoredCandidate) -> dict[str, Any]:
    return {
        "appid": cand.steam.appid,
        "name": cand.steam.name,
        "heuristic_matched": cand.decision.matched,
        "combined_score": round(float(cand.decision.combined_score), 4),
        "heuristic_reason": cand.decision.reason,
        "verifiers": _serialize_verifiers(cand.decision.verifier_scores),
    }


def _row_to_entry(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    raw_payload = data.pop("payload_json", "{}")
    data["matched"] = bool(data["matched"])
    data["decision_verified"] = bool(data["decision_verified"])
    data["payload"] = json.loads(raw_payload)
    return data


class MatchAuditLog:
    """Indexed SQLite WAL audit log storing minimal per-game matching diagnostics."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def __enter__(self) -> MatchAuditLog:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    def record_match(
        self,
        run_type: str,
        item: GogCatalogItem,
        decision: MatchDecision,
        *,
        search_mode: str,
        scored_candidates: list[ScoredCandidate] | None = None,
        excluded_steam_candidates: list[int] | None = None,
        steam_details_missing: list[int] | None = None,
        manual_status: str | None = None,
        next_check_at: str | None = None,
        duration_ms: float | None = None,
        logged_at: datetime | None = None,
    ) -> int:
        """Validate minimal-cache invariants and persist one match attempt."""
        logged_at_iso = utc_now_iso(logged_at)
        placement = _resolve_placement(decision, manual_status)
        ranked = sorted(
            scored_candidates or [],
            key=lambda c: (c.decision.matched, c.decision.combined_score),
            reverse=True,
        )
        verdict_payload = (
            decision.decision_verdict.model_dump(mode="json")
            if decision.decision_verdict is not None
            else None
        )
        payload: dict[str, Any] = {
            "candidates": [_serialize_candidate(cand) for cand in ranked],
            "selected_verifiers": _serialize_verifiers(decision.verifier_scores),
            "decision_verdict": verdict_payload,
            "excluded_steam_candidates": list(excluded_steam_candidates or []),
            "steam_details_missing": list(steam_details_missing or []),
        }
        assert_no_forbidden_keys(payload)
        payload_json = json.dumps(payload, ensure_ascii=False)

        cursor = self._conn.execute(
            "INSERT INTO match_logs ("
            "logged_at, run_type, gog_id, gog_title, gog_url, search_mode, "
            "placement, matched, match_tier, steam_appid, combined_score, "
            "decision_band, decision_verified, decision_model, decision_confidence, "
            "manual_status, next_check_at, reason, candidate_count, duration_ms, payload_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                logged_at_iso, run_type, item.gog_id, item.title, item.url, search_mode,
                placement, int(decision.matched), decision.match_tier, decision.steam_appid,
                float(decision.combined_score), decision.decision_band,
                int(decision.decision_verified), decision.decision_model,
                decision.decision_confidence, manual_status, next_check_at, decision.reason,
                len(ranked), float(duration_ms) if duration_ms is not None else None,
                payload_json,
            ),
        )
        self._conn.commit()
        return int(cursor.lastrowid or 0)

    def get_by_gog_id(self, gog_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """Return newest-first match audit entries for a GOG game ID."""
        return self.query_entries(gog_id=gog_id, limit=limit)

    def get_by_steam_appid(self, steam_appid: int, *, limit: int = 20) -> list[dict[str, Any]]:
        """Return newest-first match audit entries for a Steam App ID."""
        return self.query_entries(steam_appid=steam_appid, limit=limit)

    def query_entries(
        self,
        *,
        gog_id: str | None = None,
        steam_appid: int | None = None,
        placement: str | None = None,
        run_type: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Query newest-first audit entries filtered by optional indexed columns."""
        filters = [
            (col, val)
            for col, val in (
                ("gog_id", gog_id),
                ("steam_appid", steam_appid),
                ("placement", placement),
                ("run_type", run_type),
            )
            if val is not None
        ]
        clauses = [f"{col} = ?" for col, _ in filters]
        params: list[Any] = [val for _, val in filters]
        where_sql = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT * FROM match_logs {where_sql}ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()
        return [_row_to_entry(row) for row in rows]


def _format_verifier_line(verifier: dict[str, Any]) -> str:
    details = verifier.get("details") or ""
    suffix = f" — {details}" if details else ""
    return (
        f"      * {verifier.get('name', '?')}: {float(verifier.get('score', 0.0)):.4f} "
        f"(available={bool(verifier.get('available', True))}){suffix}"
    )


def format_audit_entry(entry: dict[str, Any]) -> str:
    """Format a single `MatchAuditLog` row dict into a human-readable diagnostic summary."""
    payload = entry.get("payload") or {}
    conf = entry.get("decision_confidence")
    conf_str = f"{float(conf):.4f}" if conf is not None else "-"
    dur = entry.get("duration_ms")
    dur_str = f"{float(dur):.1f}ms" if dur is not None else "-"

    lines: list[str] = [
        f"[{entry.get('logged_at', '-')}] GOG {entry.get('gog_id', '?')} — "
        f"{entry.get('gog_title', '?')}",
        f"  URL: {entry.get('gog_url', '-')}",
        (
            f"  Run: {entry.get('run_type', '-')} | Search: {entry.get('search_mode', '-')} | "
            f"Placement: {entry.get('placement', '-')} | Tier: {entry.get('match_tier', '-')} | "
            f"Matched: {bool(entry.get('matched'))} | Steam AppID: {entry.get('steam_appid')}"
        ),
        (
            f"  Score: {float(entry.get('combined_score', 0.0)):.4f} | "
            f"Band: {entry.get('decision_band') or '-'} | "
            f"Verified: {bool(entry.get('decision_verified'))} | "
            f"Model: {entry.get('decision_model') or '-'} | Confidence: {conf_str} | "
            f"Duration: {dur_str}"
        ),
    ]
    if entry.get("manual_status") or entry.get("next_check_at"):
        lines.append(
            f"  Manual: {entry.get('manual_status') or '-'} | "
            f"Next check: {entry.get('next_check_at') or '-'}"
        )
    lines.append(f"  Reason: {entry.get('reason', '-')}")

    excluded = payload.get("excluded_steam_candidates") or []
    missing = payload.get("steam_details_missing") or []
    if excluded or missing:
        lines.append(f"  Skipped Steam IDs: excluded={excluded}, details_missing={missing}")

    verdict = payload.get("decision_verdict")
    if isinstance(verdict, dict):
        noul = verdict.get("noul_probability")
        noul_str = f"{float(noul):.4f}" if noul is not None else "-"
        probs = verdict.get("choice_probabilities") or {}
        probs_str = ", ".join(f"{k}={float(v):.4f}" for k, v in probs.items()) or "-"
        lines.extend(
            [
                "  Decision Verdict:",
                f"    choice_key={verdict.get('choice_key')!r}"
                f" | is_match={verdict.get('is_match')}"
                f" | selected_appid={verdict.get('selected_appid')}"
                f" | noul_probability={noul_str}",
                f"    choice_probabilities=[{probs_str}]"
                f" | images_sent={verdict.get('images_sent', 0)}"
                f" | text_only_fallback={bool(verdict.get('text_only_fallback', False))}",
                f"    verdict_reason={verdict.get('reason') or '-'}",
            ]
        )

    candidates = payload.get("candidates") or []
    if candidates:
        lines.append(f"  Candidates ({len(candidates)}):")
        for cand in candidates:
            lines.append(
                f"    - Steam {cand.get('appid')} ({cand.get('name', '?')}): "
                f"score={float(cand.get('combined_score', 0.0)):.4f}, "
                f"heuristic_matched={bool(cand.get('heuristic_matched'))}, "
                f"reason={cand.get('heuristic_reason') or '-'}"
            )
            for verifier in cand.get("verifiers") or []:
                lines.append(_format_verifier_line(verifier))
    else:
        selected_verifiers = payload.get("selected_verifiers") or []
        if selected_verifiers:
            lines.append("  Selected Verifiers:")
            for verifier in selected_verifiers:
                lines.append(_format_verifier_line(verifier))

    return "\n".join(lines)
