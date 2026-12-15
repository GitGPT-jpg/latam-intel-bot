"""Persistent claims, not exactly-once delivery.

Call init_delivery_store before use. Connections resolve database.DB_PATH on every
call. No network, payload logging, exception text or credentials are stored here.
Inbox uncertainty is encoded as failed/error_code=uncertain to keep its four-state
schema; it is never claimable. Only declare a failure retryable when the caller
knows there were no external side effects. Recover claims only after their workers
have stopped; a timestamp alone cannot establish that a worker is dead.
"""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from hashlib import sha256

import aiosqlite

import database

BUSY_TIMEOUT_MS = 10_000
MAX_ATTEMPTS = 3
_ERROR_CODES = frozenset({
    "", "uncertain", "timeout", "network_error", "provider_rejected",
    "processing_failed", "internal_error", "invalid_request", "stale_claim",
})
_UNKNOWN_OUTCOME_CODES = frozenset({"uncertain", "timeout", "network_error", "stale_claim"})


class QueueFullError(RuntimeError):
    """The entire enqueue transaction was rolled back; callers may return 503."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_error_code(value: str) -> str:
    # An allowlist, not a regex: even an alphanumeric token must not be persisted.
    return value if isinstance(value, str) and value in _ERROR_CODES else "internal_error"


def _require_string(value: str, *, empty: bool = False) -> None:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValueError("expected a valid string")


def _require_limit(value: int, *, maximum: int | None = None) -> None:
    if (
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        or (maximum is not None and value > maximum)
    ):
        raise ValueError("invalid limit")


@asynccontextmanager
async def _connect(*, write: bool = False):
    async with aiosqlite.connect(
        database.DB_PATH, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None
    ) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}"):
            pass
        if write:
            await db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            if write:
                await db.commit()
        except BaseException:
            if write:
                await db.rollback()
            raise


async def init_delivery_store() -> None:
    """Idempotently create the inbox and per-version/per-recipient ledger."""
    statements = (
        """CREATE TABLE IF NOT EXISTS webhook_inbox (
            message_id TEXT PRIMARY KEY NOT NULL,
            phone TEXT NOT NULL,
            text TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending', 'processing', 'completed', 'failed')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            error_code TEXT NOT NULL DEFAULT ''
        )""",
        """CREATE TABLE IF NOT EXISTS deliveries (
            id INTEGER PRIMARY KEY,
            report_type TEXT NOT NULL,
            date TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            recipient TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN (
                    'pending', 'sending', 'accepted', 'delivered', 'failed', 'uncertain'
                )),
            message_id TEXT,
            error_code TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),
            updated_at TEXT NOT NULL,
            UNIQUE(report_type, date, content_hash, recipient)
        )""",
        """CREATE INDEX IF NOT EXISTS idx_webhook_inbox_status
            ON webhook_inbox(status, created_at)""",
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_deliveries_message_id
            ON deliveries(message_id) WHERE message_id IS NOT NULL""",
    )
    async with _connect(write=True) as db:
        for statement in statements:
            await db.execute(statement)


async def enqueue_webhook(
    messages: list[dict], *, max_queue: int | None = None
) -> list[str]:
    """Insert new IDs only, atomically; replays never replace the original payload.

    max_queue counts pending, processing and retryable failed rows, not historical
    completions/uncertainties. Duplicate-only replays succeed even at capacity.
    Overflow raises QueueFullError with no inserts committed. Returned IDs are
    only the newly persisted IDs, in batch order.
    """
    if max_queue is not None:
        _require_limit(max_queue)
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError("invalid webhook message")
        for key in ("id", "phone", "text"):
            _require_string(message.get(key), empty=key == "text")
    accepted = []
    async with _connect(write=True) as db:
        now = _now()
        for message in messages:
            async with db.execute(
                """INSERT OR IGNORE INTO webhook_inbox
                    (message_id, phone, text, status, created_at, updated_at)
                    VALUES (?, ?, ?, 'pending', ?, ?)""",
                (message["id"], message["phone"], message["text"], now, now),
            ) as cursor:
                if cursor.rowcount == 1:
                    accepted.append(message["id"])
        if max_queue is not None and accepted:
            async with db.execute(
                """SELECT COUNT(*) FROM webhook_inbox
                    WHERE status IN ('pending', 'processing')
                       OR (status = 'failed' AND error_code != 'uncertain')"""
            ) as cursor:
                if (await cursor.fetchone())[0] > max_queue:
                    raise QueueFullError("webhook queue capacity exceeded")
    return accepted


async def claim_webhook(message_id: str) -> bool:
    """CAS pending/retryable failed -> processing; uncertain failures stay blocked."""
    _require_string(message_id)
    async with _connect(write=True) as db:
        async with db.execute(
            """UPDATE webhook_inbox
                SET status = 'processing', updated_at = ?, error_code = ''
                WHERE message_id = ? AND (
                    status = 'pending' OR (status = 'failed' AND error_code != 'uncertain')
                )""",
            (_now(), message_id),
        ) as cursor:
            return cursor.rowcount == 1


async def finish_webhook(
    message_id: str, status: str = "completed", error_code: str = ""
) -> bool:
    """Finish a processing claim only.

    status=uncertain is stored as failed/error_code=uncertain. Timeout/network
    errors also become uncertain, even if the caller asks for failed. A plain
    failed means a confirmed side-effect-free failure, eligible for explicit retry.
    """
    _require_string(message_id)
    if status not in ("completed", "failed", "uncertain"):
        raise ValueError("invalid webhook completion status")
    code = _safe_error_code(error_code)
    if status == "uncertain" or (status == "failed" and code in _UNKNOWN_OUTCOME_CODES):
        status, code = "failed", "uncertain"
    elif status == "completed":
        code = ""
    async with _connect(write=True) as db:
        async with db.execute(
            """UPDATE webhook_inbox SET status = ?, updated_at = ?, error_code = ?
                WHERE message_id = ? AND status = 'processing'""",
            (status, _now(), code, message_id),
        ) as cursor:
            return cursor.rowcount == 1


async def pending_webhooks(
    limit: int = 100, *, include_failed: bool = False
) -> list[dict]:
    """Read durable pending work; optionally include confirmed failures, never processing.

    Reading does not claim work. Each consumer must call claim_webhook before
    executing side effects. Uncertain failures are always excluded.
    """
    _require_limit(limit)
    async with _connect() as db:
        async with db.execute(
            """SELECT * FROM webhook_inbox
                WHERE status = 'pending'
                   OR (? AND status = 'failed' AND error_code != 'uncertain')
                ORDER BY created_at, message_id LIMIT ?""",
            (include_failed, limit),
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


async def pending_count() -> int:
    """Count durable work awaiting processing; drives the worker poll loop."""
    async with _connect() as db:
        async with db.execute(
            """SELECT COUNT(*) FROM webhook_inbox
               WHERE status IN ('pending', 'processing')
                  OR (status = 'failed' AND error_code != 'uncertain')"""
        ) as cursor:
            return (await cursor.fetchone())[0]


async def pending_deliveries_for(report_type: str, report_date: str) -> int:
    """Count pending/sending delivery records for a specific report type + date.

    Used by the scheduler to decide whether a report send has fully completed
    across all recipients (no pending or sending entries remain).
    """
    async with _connect() as db:
        async with db.execute(
            """SELECT COUNT(*) FROM deliveries
               WHERE report_type = ? AND date = ?
                  AND status IN ('pending', 'sending')""",
            (report_type, report_date),
        ) as cursor:
            return (await cursor.fetchone())[0]


async def claim_delivery(
    report_type: str, report_date: str, content: str, recipient: str,
    *, max_attempts: int = MAX_ATTEMPTS,
) -> dict | None:
    """Atomically acquire one version/recipient; attempts count acquired sends.

    UTF-8 SHA-256 of the exact content defines a version. Failed rows can be
    explicitly reclaimed up to max_attempts (1..3); all other nonpending states
    block sends. Provider acceptance is not proof of delivery.
    """
    for value in (report_type, report_date, recipient):
        _require_string(value)
    _require_string(content, empty=True)
    _require_limit(max_attempts, maximum=MAX_ATTEMPTS)
    if max_attempts == 0:
        raise ValueError("max_attempts must be positive")
    key = (report_type, report_date, sha256(content.encode("utf-8")).hexdigest(), recipient)
    async with _connect(write=True) as db:
        now = _now()
        await db.execute(
            """INSERT OR IGNORE INTO deliveries
                (report_type, date, content_hash, recipient, updated_at)
                VALUES (?, ?, ?, ?, ?)""",
            (*key, now),
        )
        async with db.execute(
            """UPDATE deliveries SET status = 'sending', attempts = attempts + 1,
                    message_id = NULL, error_code = '', updated_at = ?
                WHERE report_type = ? AND date = ? AND content_hash = ? AND recipient = ?
                    AND status IN ('pending', 'failed') AND attempts < ?""",
            (now, *key, max_attempts),
        ) as cursor:
            if cursor.rowcount != 1:
                return None
        async with db.execute(
            """SELECT * FROM deliveries
                WHERE report_type = ? AND date = ? AND content_hash = ? AND recipient = ?""",
            key,
        ) as cursor:
            return dict(await cursor.fetchone())


async def finish_delivery(
    id: int, status: str, message_id: str | None = None, error_code: str = "",
    *, attempt: int | None = None,
) -> bool:
    """CAS sending -> accepted/delivered/failed/uncertain.

    Pass attempt=claim['attempts'] to fence a late result from an earlier attempt.
    accepted/delivered require a provider message ID. Only confirmed nonsends
    should be failed; timeout/network failures are forced to uncertain. False
    means missing, already finalized, recovered, or mismatched attempt.
    """
    if status not in ("accepted", "delivered", "failed", "uncertain"):
        raise ValueError("invalid delivery completion status")
    if message_id is not None:
        _require_string(message_id)
    if status in ("accepted", "delivered") and message_id is None:
        raise ValueError("provider message ID required")
    if attempt is not None:
        _require_limit(attempt, maximum=MAX_ATTEMPTS)
        if attempt == 0:
            raise ValueError("attempt must be positive")
    code = _safe_error_code(error_code)
    if status == "failed" and code in _UNKNOWN_OUTCOME_CODES:
        status = "uncertain"
    if status in ("accepted", "delivered"):
        code = ""
    elif status == "uncertain" and not code:
        code = "uncertain"
    async with _connect(write=True) as db:
        async with db.execute(
            """UPDATE deliveries
                SET status = ?, message_id = ?, error_code = ?, updated_at = ?
                WHERE id = ? AND status = 'sending' AND (? IS NULL OR attempts = ?)""",
            (status, message_id, code, _now(), id, attempt, attempt),
        ) as cursor:
            return cursor.rowcount == 1


async def get_delivery_summary(
    report_type: str, report_date: str, content: str
) -> dict[str, int]:
    """Counts for this exact version only; absent statuses have zero counts."""
    for value in (report_type, report_date):
        _require_string(value)
    _require_string(content, empty=True)
    counts = dict.fromkeys(("accepted", "delivered", "failed", "uncertain"), 0)
    async with _connect() as db:
        async with db.execute(
            """SELECT status, COUNT(*) AS count FROM deliveries
                WHERE report_type = ? AND date = ? AND content_hash = ?
                GROUP BY status""",
            (report_type, report_date, sha256(content.encode("utf-8")).hexdigest()),
        ) as cursor:
            for row in await cursor.fetchall():
                if row["status"] in counts:
                    counts[row["status"]] = row["count"]
    return counts


async def recent_deliveries(limit: int) -> list[dict]:
    """Recent WhatsApp attempts for the authenticated admin view."""
    _require_limit(limit, maximum=500)
    async with _connect() as db:
        rows = await db.execute_fetchall(
            "SELECT * FROM deliveries ORDER BY updated_at DESC, id DESC LIMIT ?", (limit,)
        )
        return [dict(row) for row in rows]


async def get_deliveries(
    report_type: str, report_date: str | None = None
) -> list[dict]:
    """All delivery rows for a given report type/date, ordered by id.

    Useful for admin endpoints that need per-recipient status inspection.
    If report_date is omitted, returns all deliveries for that report type
    across dates.
    """
    _require_string(report_type)
    params: list = [report_type]
    where = "report_type = ?"
    if report_date is not None:
        _require_string(report_date)
        where += " AND date = ?"
        params.append(report_date)
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            f"""SELECT * FROM deliveries
                WHERE {where}
                ORDER BY id""",
            params,
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


async def update_receipt(message_id: str, status: str) -> bool:
    """Trusted callers ONLY: verify webhook authenticity before calling this.

    No signature verification or network here. Only accepted -> delivered is
    allowed (read maps to delivered). sent/accepted/failed/unknown/replayed or
    out-of-order receipts do not promote, demote, or reopen any claim.
    """
    _require_string(message_id)
    if status not in ("delivered", "read"):
        return False
    async with _connect(write=True) as db:
        async with db.execute(
            """UPDATE deliveries SET status = 'delivered', error_code = '', updated_at = ?
                WHERE message_id = ? AND status = 'accepted'""",
            (_now(), message_id),
        ) as cursor:
            return cursor.rowcount == 1


async def recover_stale_claims() -> dict[str, int]:
    """Startup-only recovery after stopping old workers, not a live-worker sweep.

    All sending -> uncertain; all processing -> failed/error_code=uncertain.
    Neither can be automatically reclaimed. Durable pending work is untouched.
    This favors duplicate prevention over automatic recovery/guaranteed delivery.
    """
    async with _connect(write=True) as db:
        now = _now()
        async with db.execute(
            """UPDATE deliveries SET status = 'uncertain', error_code = 'stale_claim',
                    updated_at = ? WHERE status = 'sending'""",
            (now,),
        ) as cursor:
            deliveries = cursor.rowcount
        async with db.execute(
            """UPDATE webhook_inbox SET status = 'failed', error_code = 'uncertain',
                    updated_at = ? WHERE status = 'processing'""",
            (now,),
        ) as cursor:
            webhooks = cursor.rowcount
    return {"deliveries": deliveries, "webhooks": webhooks}
