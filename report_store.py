"""Atomic storage of a report and the evidence snapshot used to generate it."""

import json
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

import database


async def init_report_store():
    async with aiosqlite.connect(database.DB_PATH, timeout=30) as db:
        await db.execute("PRAGMA busy_timeout = 30000")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS report_artifacts (
                report_date TEXT PRIMARY KEY,
                briefing_json TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                quality_json TEXT NOT NULL
            )
        """)
        await db.commit()


async def save_report_bundle(
    report_date: str,
    content: str,
    summary: str,
    risk_level: str,
    briefing: dict,
    evidence: list[dict],
    quality: dict,
):
    """Keep Markdown, validated structure and evidence consistent in one transaction."""
    await init_report_store()
    serialized = [
        json.dumps(value, ensure_ascii=False, allow_nan=False)
        for value in (briefing, evidence, quality)
    ]
    async with aiosqlite.connect(database.DB_PATH, timeout=30) as db:
        await db.execute("PRAGMA busy_timeout = 30000")
        await db.execute(
            """
            INSERT INTO daily_reports
                (report_date, content, summary, risk_level, created_at, sent)
            VALUES (?, ?, ?, ?, ?, 0)
            ON CONFLICT(report_date) DO UPDATE SET
                content = excluded.content,
                summary = excluded.summary,
                risk_level = excluded.risk_level,
                created_at = excluded.created_at
        """,
            (report_date, content, summary, risk_level, datetime.now(timezone.utc).isoformat()),
        )
        await db.execute(
            """
            INSERT INTO report_artifacts VALUES (?, ?, ?, ?)
            ON CONFLICT(report_date) DO UPDATE SET
                briefing_json = excluded.briefing_json,
                evidence_json = excluded.evidence_json,
                quality_json = excluded.quality_json
        """,
            (report_date, *serialized),
        )
        await db.commit()


async def get_report_bundle(
    report_date: str | None = None, *, read_only: bool = False
) -> dict | None:
    """Read an existing edition. External readers never migrate the publisher's DB."""
    path = database.DB_PATH
    if read_only:
        # mode=ro still sees committed WAL updates. immutable=1 could return stale data.
        path = Path(path).expanduser().resolve(strict=True).as_uri() + "?mode=ro"
    else:
        await init_report_store()
    async with aiosqlite.connect(path, uri=read_only, timeout=30) as db:
        db.row_factory = aiosqlite.Row
        if read_only and not await db.execute_fetchall(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='report_artifacts'"
        ):
            query = """
                SELECT d.*, NULL AS briefing_json, NULL AS evidence_json, NULL AS quality_json
                FROM daily_reports d
            """
        else:
            query = """
                SELECT d.*, a.briefing_json, a.evidence_json, a.quality_json
                FROM daily_reports d
                LEFT JOIN report_artifacts a USING(report_date)
            """
        params = ()
        if report_date is not None:
            query += " WHERE d.report_date = ?"
            params = (report_date,)
        query += " ORDER BY d.report_date DESC LIMIT 1"
        async with db.execute(query, params) as cursor:
            row = await cursor.fetchone()
    if row is None:
        return None
    result = dict(row)
    for key, default in (("briefing", None), ("evidence", []), ("quality", {})):
        raw = result.pop(f"{key}_json")
        result[key] = json.loads(raw) if raw else default
    return result


async def list_reports(limit: int = 30) -> list[dict]:
    async with aiosqlite.connect(database.DB_PATH, timeout=30) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT report_date, summary, risk_level, created_at, sent
            FROM daily_reports ORDER BY report_date DESC LIMIT ?
        """,
            (max(1, min(limit, 90)),),
        ) as cursor:
            rows = await cursor.fetchall()
    return [dict(row) for row in rows]
