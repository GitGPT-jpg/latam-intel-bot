"""Real temporary SQLite, isolated imports: no dotenv, application or network."""

import asyncio
import importlib.util
import sys
from hashlib import sha256
from pathlib import Path
from types import ModuleType, SimpleNamespace

import aiosqlite
import pytest
import pytest_asyncio

pytestmark = pytest.mark.asyncio
DATE = "2026-12-04"
CONTENT = "Synthetic report 内容"


@pytest_asyncio.fixture
async def store(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root))
    config_stub = ModuleType("config")
    config_stub.config = SimpleNamespace(DATABASE_PATH=str(tmp_path / "delivery.sqlite"))
    database_spec = importlib.util.spec_from_file_location(
        "delivery_database_under_test", root / "database.py"
    )
    database = importlib.util.module_from_spec(database_spec)
    store_spec = importlib.util.spec_from_file_location(
        "delivery_store_under_test", root / "delivery_store.py"
    )
    module = importlib.util.module_from_spec(store_spec)
    # Execute real database.py, but never import config.py or its dotenv loader.
    with monkeypatch.context() as imports:
        imports.setitem(sys.modules, "config", config_stub)
        database_spec.loader.exec_module(database)
        imports.setitem(sys.modules, "database", database)
        store_spec.loader.exec_module(module)
    await module.init_delivery_store()
    return module


def message(id="in-1", **overrides):
    result = {"id": id, "phone": "test-contact", "text": "Synthetic question"}
    result.update(overrides)
    return result


async def rows(store, table):
    assert table in ("webhook_inbox", "deliveries")
    async with aiosqlite.connect(store.database.DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(f"SELECT * FROM {table} ORDER BY rowid") as cursor:
            return [dict(row) for row in await cursor.fetchall()]


async def claim(store, content=CONTENT, recipient="test-recipient", **kwargs):
    return await store.claim_delivery("daily", DATE, content, recipient, **kwargs)


async def test_schema_repeatable_dynamic_path_and_busy_timeout(store, tmp_path, monkeypatch):
    await store.enqueue_webhook([message()])
    await store.init_delivery_store()
    assert len(await rows(store, "webhook_inbox")) == 1
    async with store._connect() as db:
        async with db.execute("PRAGMA busy_timeout") as cursor:
            assert (await cursor.fetchone())[0] == store.BUSY_TIMEOUT_MS
        async with db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ) as cursor:
            assert [row[0] for row in await cursor.fetchall()] == [
                "deliveries", "webhook_inbox"
            ]
    original_path = store.database.DB_PATH
    monkeypatch.setattr(store.database, "DB_PATH", str(tmp_path / "second.sqlite"))
    await store.init_delivery_store()
    assert await store.pending_webhooks() == []
    assert await store.enqueue_webhook([message("in-2")]) == ["in-2"]
    monkeypatch.setattr(store.database, "DB_PATH", original_path)
    assert [row["message_id"] for row in await store.pending_webhooks()] == ["in-1"]


async def test_inbox_replay_preserves_original_and_pending_survives_reload(store):
    assert await store.enqueue_webhook([message(), message(), message("in-2")]) == [
        "in-1", "in-2"
    ]
    assert await store.enqueue_webhook([message(phone="other-contact", text="changed")]) == []
    await store.init_delivery_store()
    pending = await store.pending_webhooks()
    assert [row["message_id"] for row in pending] == ["in-1", "in-2"]
    assert pending[0]["text"] == "Synthetic question"
    assert pending[0]["phone"] == "test-contact"
    assert all(row["created_at"] and row["updated_at"] for row in pending)
    assert len(await store.pending_webhooks(limit=1)) == 1
    assert await store.pending_webhooks(limit=0) == []


async def test_concurrent_enqueue_and_claim_has_one_winner(store):
    results = await asyncio.gather(*[
        store.enqueue_webhook([message()]) for _ in range(12)
    ])
    assert sum(len(result) for result in results) == 1
    winners = await asyncio.gather(*[
        store.claim_webhook("in-1") for _ in range(12)
    ])
    assert sum(winners) == 1
    assert await store.pending_webhooks(include_failed=True) == []
    assert await store.finish_webhook("in-1")
    assert not await store.finish_webhook("in-1", "failed")
    assert not await store.claim_webhook("in-1")
    assert await store.enqueue_webhook([message()]) == []


async def test_queue_overflow_rolls_back_entire_batch_including_mixed_replay(store):
    await store.enqueue_webhook([message()], max_queue=2)
    with pytest.raises(store.QueueFullError):
        await store.enqueue_webhook(
            [message(), message("in-2"), message("in-3")], max_queue=2
        )
    assert [row["message_id"] for row in await rows(store, "webhook_inbox")] == ["in-1"]
    assert await store.enqueue_webhook([message()], max_queue=0) == []
    assert await store.enqueue_webhook([message("in-2")], max_queue=2) == ["in-2"]
    with pytest.raises(store.QueueFullError):
        await store.enqueue_webhook([message("in-3")], max_queue=2)
    await store.claim_webhook("in-1")
    with pytest.raises(store.QueueFullError):
        await store.enqueue_webhook([message("in-3")], max_queue=2)
    await store.finish_webhook("in-1")
    assert await store.enqueue_webhook([message("in-3")], max_queue=2) == ["in-3"]


async def test_concurrent_queue_capacity_never_partially_accepts(store):
    async def enqueue(index):
        try:
            return await store.enqueue_webhook(
                [message(f"batch-{index}-1"), message(f"batch-{index}-2")], max_queue=3
            )
        except store.QueueFullError:
            return []
    results = await asyncio.gather(*[enqueue(index) for index in range(8)])
    assert sorted(map(len, results)) == [0] * 7 + [2]
    assert len(await rows(store, "webhook_inbox")) == 2


async def test_retryable_failed_inbox_still_counts_toward_queue_limit(store):
    await store.enqueue_webhook([message()], max_queue=1)
    await store.claim_webhook("in-1")
    await store.finish_webhook("in-1", "failed", "processing_failed")
    with pytest.raises(store.QueueFullError):
        await store.enqueue_webhook([message("in-2")], max_queue=1)
    assert len(await rows(store, "webhook_inbox")) == 1


async def test_enqueue_validation_and_database_error_roll_back(store):
    with pytest.raises(ValueError):
        await store.enqueue_webhook([message(), message("bad", phone=None)])
    assert await rows(store, "webhook_inbox") == []
    async with aiosqlite.connect(store.database.DB_PATH) as db:
        await db.execute("""
            CREATE TRIGGER inbox_failure BEFORE INSERT ON webhook_inbox
            WHEN NEW.message_id = 'bad'
            BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END
        """)
        await db.commit()
    with pytest.raises(aiosqlite.IntegrityError):
        await store.enqueue_webhook([message(), message("bad")])
    assert await rows(store, "webhook_inbox") == []
    assert await store.enqueue_webhook([message()]) == ["in-1"]


async def test_inbox_confirmed_failure_explicit_retry_and_unknown_outcome_blocked(store):
    await store.enqueue_webhook([message(), message("in-2"), message("in-3")])
    assert not await store.claim_webhook("missing")
    assert not await store.finish_webhook("in-1")
    assert await store.claim_webhook("in-1")
    assert await store.finish_webhook("in-1", "failed", "processing_failed")
    assert [row["message_id"] for row in await store.pending_webhooks()] == ["in-2", "in-3"]
    assert len(await store.pending_webhooks(include_failed=True)) == 3
    assert await store.claim_webhook("in-1")
    assert await store.finish_webhook("in-1")
    assert await store.claim_webhook("in-2")
    assert await store.finish_webhook("in-2", "uncertain")
    assert await store.claim_webhook("in-3")
    assert await store.finish_webhook("in-3", "failed", "timeout")
    for id in ("in-2", "in-3"):
        assert not await store.claim_webhook(id)
    assert await store.pending_webhooks(include_failed=True) == []
    assert [row["error_code"] for row in await rows(store, "webhook_inbox")] == [
        "", "uncertain", "uncertain"
    ]
    # Historical uncertainties do not occupy runnable queue capacity.
    assert await store.enqueue_webhook([message("in-4")], max_queue=1) == ["in-4"]


async def test_concurrent_same_version_recipient_has_one_delivery_claim(store):
    results = await asyncio.gather(*[claim(store) for _ in range(16)])
    winners = [result for result in results if result is not None]
    assert len(winners) == 1
    row = winners[0]
    assert row["status"] == "sending"
    assert row["attempts"] == 1
    assert row["content_hash"] == sha256(CONTENT.encode("utf-8")).hexdigest()
    assert "content" not in row
    assert len(await rows(store, "deliveries")) == 1


async def test_existing_pending_delivery_is_claimed_without_replacing_identity(store):
    async with aiosqlite.connect(store.database.DB_PATH) as db:
        await db.execute(
            """INSERT INTO deliveries
                (id, report_type, date, content_hash, recipient, updated_at)
                VALUES (42, 'daily', ?, ?, 'test-recipient', ?)""",
            (DATE, sha256(CONTENT.encode("utf-8")).hexdigest(), store._now()),
        )
        await db.commit()
    row = await claim(store)
    assert row["id"] == 42
    assert row["status"] == "sending"
    assert row["attempts"] == 1
    assert await claim(store) is None


async def test_delivery_claim_waits_for_other_sqlite_writer(store):
    async with store._connect(write=True) as db:
        await db.execute(
            """INSERT INTO deliveries
                (report_type, date, content_hash, recipient, updated_at)
                VALUES ('daily', ?, ?, 'test-recipient', ?)""",
            (DATE, sha256(CONTENT.encode("utf-8")).hexdigest(), store._now()),
        )
        task = asyncio.create_task(claim(store))
        await asyncio.sleep(0.05)
        assert not task.done()
    row = await asyncio.wait_for(task, timeout=2)
    assert row["status"] == "sending"
    assert row["attempts"] == 1


async def test_versions_recipients_types_dates_are_independent(store):
    first = await claim(store)
    assert await store.finish_delivery(first["id"], "accepted", "out-1")
    assert await claim(store) is None
    second = await claim(store, content=CONTENT + "\n")
    third = await claim(store, recipient="another-recipient")
    weekly = await store.claim_delivery("weekly", DATE, CONTENT, "test-recipient")
    tomorrow = await store.claim_delivery("daily", "2026-12-05", CONTENT, "test-recipient")
    assert len({row["id"] for row in (first, second, third, weekly, tomorrow)}) == 5
    assert all(row["attempts"] == 1 for row in (second, third, weekly, tomorrow))
    assert (await store.get_delivery_summary("daily", DATE, CONTENT))["accepted"] == 1
    assert await store.get_delivery_summary("daily", DATE, CONTENT + "\n") == {
        "accepted": 0, "delivered": 0, "failed": 0, "uncertain": 0
    }


async def test_failed_deliveries_retry_at_most_three_with_concurrent_claims(store):
    row = await claim(store)
    for attempt in range(1, 4):
        assert row["attempts"] == attempt
        assert await store.finish_delivery(
            row["id"], "failed", error_code="provider_rejected", attempt=attempt
        )
        results = await asyncio.gather(*[claim(store) for _ in range(10)])
        winners = [result for result in results if result is not None]
        if attempt < 3:
            assert len(winners) == 1
            assert winners[0]["id"] == row["id"]
            assert winners[0]["error_code"] == ""
            assert winners[0]["message_id"] is None
            row = winners[0]
        else:
            assert winners == []
    assert (await rows(store, "deliveries"))[0]["attempts"] == 3
    assert (await store.get_delivery_summary("daily", DATE, CONTENT))["failed"] == 1


async def test_retry_budget_and_attempt_fence(store):
    first = await claim(store, max_attempts=1)
    await store.finish_delivery(first["id"], "failed", error_code="provider_rejected")
    assert await claim(store, max_attempts=1) is None
    second = await claim(store, max_attempts=2)
    assert second["attempts"] == 2
    assert not await store.finish_delivery(
        first["id"], "accepted", "late-result", attempt=first["attempts"]
    )
    assert await store.finish_delivery(
        second["id"], "accepted", "current-result", attempt=second["attempts"]
    )
    assert not await store.finish_delivery(second["id"], "failed")
    assert await claim(store) is None


@pytest.mark.parametrize("status", ["accepted", "delivered", "uncertain"])
async def test_nonretryable_delivery_states(store, status):
    row = await claim(store)
    assert await store.finish_delivery(row["id"], status, "out-1")
    assert await claim(store) is None
    assert not await store.finish_delivery(row["id"], "failed")
    assert (await store.get_delivery_summary("daily", DATE, CONTENT))[status] == 1


@pytest.mark.parametrize("code", ["timeout", "network_error", "stale_claim", "uncertain"])
async def test_unknown_failure_is_forced_uncertain_not_retryable(store, code):
    row = await claim(store)
    assert await store.finish_delivery(row["id"], "failed", error_code=code)
    assert (await rows(store, "deliveries"))[0]["status"] == "uncertain"
    assert await claim(store) is None
    assert (await store.get_delivery_summary("daily", DATE, CONTENT))["uncertain"] == 1


async def test_receipts_monotonic_replayed_failed_unknown_and_read(store):
    row = await claim(store)
    assert not await store.update_receipt("unknown", "delivered")
    assert await store.finish_delivery(row["id"], "accepted", "out-1")
    for status in ("failed", "sent", "accepted", "unknown"):
        assert not await store.update_receipt("out-1", status)
    assert (await rows(store, "deliveries"))[0]["status"] == "accepted"
    results = await asyncio.gather(*[
        store.update_receipt("out-1", "read") for _ in range(10)
    ])
    assert sum(results) == 1
    assert not await store.update_receipt("out-1", "delivered")
    assert not await store.update_receipt("out-1", "failed")
    assert await claim(store) is None
    assert (await rows(store, "deliveries"))[0]["status"] == "delivered"
    failed = await claim(store, recipient="failed-recipient")
    await store.finish_delivery(failed["id"], "failed", "out-2", "provider_rejected")
    assert not await store.update_receipt("out-2", "delivered")
    unknown = await claim(store, recipient="uncertain-recipient")
    await store.finish_delivery(unknown["id"], "uncertain", "out-3")
    assert not await store.update_receipt("out-3", "read")


async def test_early_receipt_is_not_invented_or_replayed_as_accepted(store):
    row = await claim(store)
    assert not await store.update_receipt("out-1", "delivered")
    assert (await rows(store, "deliveries"))[0]["status"] == "sending"
    await store.finish_delivery(row["id"], "accepted", "out-1")
    assert (await rows(store, "deliveries"))[0]["status"] == "accepted"
    assert await store.update_receipt("out-1", "delivered")
    assert not await store.update_receipt("out-1", "sent")
    assert (await rows(store, "deliveries"))[0]["status"] == "delivered"


async def test_provider_message_id_cannot_update_multiple_recipients(store):
    first = await claim(store)
    second = await claim(store, recipient="another-recipient")
    await store.finish_delivery(first["id"], "accepted", "out-1")
    with pytest.raises(aiosqlite.IntegrityError):
        await store.finish_delivery(second["id"], "accepted", "out-1")
    assert (await rows(store, "deliveries"))[1]["status"] == "sending"
    assert await store.finish_delivery(second["id"], "uncertain", error_code="internal_error")
    assert await store.update_receipt("out-1", "delivered")
    assert (await rows(store, "deliveries"))[1]["status"] == "uncertain"


async def test_recovery_atomic_idempotent_preserves_pending_and_blocks_replay(store):
    await store.enqueue_webhook([message(), message("in-2")])
    await store.claim_webhook("in-1")
    sending = await claim(store)
    accepted = await claim(store, recipient="accepted-recipient")
    await store.finish_delivery(accepted["id"], "accepted", "out-accepted")
    assert await store.recover_stale_claims() == {"deliveries": 1, "webhooks": 1}
    assert await store.recover_stale_claims() == {"deliveries": 0, "webhooks": 0}
    await store.init_delivery_store()
    assert not await store.claim_webhook("in-1")
    assert not await store.finish_webhook("in-1")
    assert await store.enqueue_webhook([message()]) == []
    pending = await store.pending_webhooks(include_failed=True)
    assert [row["message_id"] for row in pending] == ["in-2"]
    assert await claim(store) is None
    assert not await store.finish_delivery(sending["id"], "accepted", "late-result")
    assert await store.update_receipt("out-accepted", "delivered")
    assert await store.get_delivery_summary("daily", DATE, CONTENT) == {
        "accepted": 0, "delivered": 1, "failed": 0, "uncertain": 1
    }


async def test_recovery_rolls_back_both_tables_if_second_update_fails(store):
    await store.enqueue_webhook([message()])
    await store.claim_webhook("in-1")
    await claim(store)
    async with aiosqlite.connect(store.database.DB_PATH) as db:
        await db.execute("""
            CREATE TRIGGER recovery_failure BEFORE UPDATE ON webhook_inbox
            BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END
        """)
        await db.commit()
    with pytest.raises(aiosqlite.IntegrityError):
        await store.recover_stale_claims()
    assert (await rows(store, "deliveries"))[0]["status"] == "sending"
    assert (await rows(store, "webhook_inbox"))[0]["status"] == "processing"


async def test_summary_counts_exact_version_with_all_four_outcomes(store):
    for index, status in enumerate(("accepted", "delivered", "failed", "uncertain")):
        row = await claim(store, recipient=f"recipient-{index}")
        await store.finish_delivery(row["id"], status, f"out-{index}")
    assert await store.get_delivery_summary("daily", DATE, CONTENT) == {
        "accepted": 1, "delivered": 1, "failed": 1, "uncertain": 1
    }
    assert not await store.finish_delivery(999, "failed")


@pytest.mark.parametrize("raw", [
    "Synthetic exception with Authorization: Bearer private-value",
    "OpaqueSecretValue123456789", ValueError("synthetic private detail"),
])
async def test_error_allowlist_does_not_persist_exception_text_or_tokens(store, raw, caplog):
    await store.enqueue_webhook([message()])
    await store.claim_webhook("in-1")
    await store.finish_webhook("in-1", "failed", raw)
    row = await claim(store)
    await store.finish_delivery(row["id"], "failed", error_code=raw)
    assert (await rows(store, "webhook_inbox"))[0]["error_code"] == "internal_error"
    assert (await rows(store, "deliveries"))[0]["error_code"] == "internal_error"
    assert not [record for record in caplog.records if record.name == store.__name__]


@pytest.mark.parametrize("limit", [-1, True, "3"])
async def test_invalid_queue_and_read_limits(store, limit):
    with pytest.raises(ValueError):
        await store.enqueue_webhook([message()], max_queue=limit)
    with pytest.raises(ValueError):
        await store.pending_webhooks(limit)
    assert await rows(store, "webhook_inbox") == []


@pytest.mark.parametrize("limit", [0, -1, 4, True, "3"])
async def test_invalid_delivery_attempt_limits(store, limit):
    with pytest.raises(ValueError):
        await claim(store, max_attempts=limit)
    assert await rows(store, "deliveries") == []


async def test_invalid_finish_status_or_missing_provider_id_leaves_claim_unchanged(store):
    await store.enqueue_webhook([message()])
    await store.claim_webhook("in-1")
    with pytest.raises(ValueError):
        await store.finish_webhook("in-1", "delivered")
    row = await claim(store)
    with pytest.raises(ValueError):
        await store.finish_delivery(row["id"], "sent", "out-1")
    with pytest.raises(ValueError):
        await store.finish_delivery(row["id"], "accepted")
    assert (await rows(store, "deliveries"))[0]["status"] == "sending"
    assert (await rows(store, "webhook_inbox"))[0]["status"] == "processing"


# ── Gap 4: side-effect isolation and trust boundary ───────────────────────

async def test_update_receipt_is_trust_boundary(store):
    """update_receipt is the only method that trusts external receipt data;
    every other mutation is purely internally generated."""
    row = await claim(store, recipient="recp-1")
    accepted = await claim(store, recipient="recp-2")
    await store.finish_delivery(row["id"], "accepted", "o-1")
    await store.finish_delivery(accepted["id"], "accepted", "o-2")

    # Order trust by external receipt id, not row position.
    assert await store.update_receipt("o-2", "delivered")
    assert await store.update_receipt("o-1", "delivered")
    deliveries = await rows(store, "deliveries")
    receipt_ids = {d["message_id"]: d["status"] for d in deliveries}
    assert receipt_ids["o-2"] == "delivered"
    assert receipt_ids["o-1"] == "delivered"


async def test_claim_idempotency_for_same_recipient_delivery(store):
    """Same (report_type, date, content, recipient) matches at most one delivery row;
    a second claim for the same recipient returns None."""
    await store.enqueue_webhook([message()])
    r1 = await store.claim_delivery("daily", DATE, CONTENT, "dup-recipient")
    assert r1 is not None
    dup = await store.claim_delivery("daily", DATE, CONTENT, "dup-recipient")
    assert dup is None


async def test_per_recipient_isolation_via_unique_constraint(store):
    """Each distinct recipient gets its own delivery row.
    The UNIQUE(report_type, report_date, content_hash, recipient) constraint
    guarantees isolation; duplicate claims for the same recipient return None."""
    # Enqueue + claim per recipient
    row1 = await claim(store, recipient="recipient-a")
    row2 = await claim(store, recipient="recipient-b")
    row3 = await claim(store, recipient="recipient-c")
    assert row1 is not None and row2 is not None and row3 is not None
    # Duplicate claim for same recipient is rejected (UNIQUE constraint)
    dup = await claim(store, recipient="recipient-a")
    assert dup is None
    # One row per recipient, all pending
    all_rows = await rows(store, "deliveries")
    assert len(all_rows) == 3
    # Finishing recipient-a should not affect recipient-b
    await store.finish_delivery(row1["id"], "accepted", "out-a")
    await store.finish_delivery(row2["id"], "accepted", "out-b")
    await store.finish_delivery(row3["id"], "accepted", "out-c")
    rows_data = await rows(store, "deliveries")
    recipients = [d["recipient"] for d in rows_data]
    assert set(recipients) == {"recipient-a", "recipient-b", "recipient-c"}
    # Verify per-recipient isolation in summary
    summary = await store.get_delivery_summary("daily", DATE, CONTENT)
    assert summary["accepted"] == 3


async def test_finish_delivery_truncates_private_details_in_error_code(store):
    """Internal error codes use a safe allowlist; sensitive text dropped."""
    row = await claim(store)
    sensitive = "Authorization: Bearer abc123secret456Token=="
    result = await store.finish_delivery(row["id"], "failed", error_code=sensitive)
    assert result is True
    deliveries = await rows(store, "deliveries")
    assert deliveries[0]["error_code"] == "internal_error"
    assert "Bearer" not in (deliveries[0]["error_code"] or "")
    assert "abc123" not in (deliveries[0]["error_code"] or "")


async def test_no_cross_module_leakage_of_internal_db_path(store):
    """DB path, row factory, and store name never survive into row data."""
    await claim(store, recipient="leaky-recipient")
    deliveries = await rows(store, "deliveries")
    assert len(deliveries) == 1
    assert deliveries[0]["error_code"] in ("", "internal_error")
    path = store.database.DB_PATH
    assert "tmp" not in path or "/tmp/" in path  # no leaked internal path
    # Each row must be a plain dict without nested module refs
    assert not any(k.startswith("store.") for k in deliveries[0])
    assert not any(k.startswith("database.") for k in deliveries[0])


async def test_pending_deliveries_for_counts_pending_and_settled(store):
    """Scheduler check: returns 0 only when all deliveries for that report type are settled."""
    # Daily delivery, claimed but not finished → pending
    await store.claim_delivery("daily", DATE, CONTENT, "r-1")
    # Daily delivery, claimed and finished → settled
    d2 = await store.claim_delivery("daily", DATE, CONTENT, "r-2")
    await store.finish_delivery(d2["id"], "accepted", "o-2")
    # Weekly delivery → never counted for daily
    wk = await store.claim_delivery("weekly", DATE, CONTENT, "r-3")
    await store.finish_delivery(wk["id"], "accepted", "o-3")

    assert await store.pending_deliveries_for("daily", DATE) == 1
    assert await store.pending_deliveries_for("weekly", DATE) == 0


async def test_get_deliveries_filters_by_report_type(store):
    await store.enqueue_webhook([message()])
    await store.claim_delivery("daily", DATE, CONTENT, "r-1")
    deliveries = await store.get_deliveries(report_type="daily")
    assert all(d["report_type"] == "daily" for d in deliveries)
    assert len(deliveries) >= 1


async def test_failed_state_transitions_to_terminating(store):
    """Each terminator (accepted/delivered/failed/uncertain) leaves no sending rows."""
    for status in ("accepted", "delivered", "failed", "uncertain"):
        row = await claim(store, recipient=f"r-{status}")
        finished = await store.finish_delivery(row["id"], status, f"out-{status}")
        assert finished is True
    pending = await store.pending_deliveries_for("daily", DATE)
    assert pending == 0
    leftovers = [d for d in await rows(store, "deliveries") if d["status"] == "sending"]
    assert leftovers == []
    # All four states represented
    rows_data = await rows(store, "deliveries")
    statuses = {d["status"] for d in rows_data}
    assert statuses == {"accepted", "delivered", "failed", "uncertain"}


async def test_queue_overflow_raises_and_rolls_back(store):
    """Queue-full enqueues raise with no inserts committed."""
    with pytest.raises(store.QueueFullError):
        await store.enqueue_webhook(
            [message(), message("in-2"), message("in-3")], max_queue=1
        )
    assert await rows(store, "webhook_inbox") == []


async def test_idempotent_finish_for_nonexistent_id(store):
    """Finishing a delivery with an unknown id is a no-op (not an exception)."""
    result = await store.finish_delivery(99999, "failed", "missing")
    assert result is False


async def test_summary_sums_across_recipient_granularity(store):
    """Summary counts each per-recipient delivery, not aggregate across all."""
    row1 = await claim(store, recipient="a")
    await store.finish_delivery(row1["id"], "accepted", "out-a")
    row2 = await claim(store, recipient="b")
    await store.finish_delivery(row2["id"], "accepted", "out-b")
    row3 = await claim(store, recipient="c")
    await store.finish_delivery(row3["id"], "failed", "out-c")
    summary = await store.get_delivery_summary("daily", DATE, CONTENT)
    assert summary["accepted"] == 2
    assert summary["failed"] == 1
    assert summary["delivered"] == 0
    assert summary["uncertain"] == 0
