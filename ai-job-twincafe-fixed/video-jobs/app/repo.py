"""All SQL lives here. Every state transition is a single atomic statement.

State machine:
    queued -> processing -> succeeded
                         -> queued   (retryable error, with backoff)
                         -> failed   (permanent error, or attempts exhausted)

All times come from the database clock, so worker clock skew cannot affect leases.
"""
from pathlib import Path
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

SCHEMA = Path(__file__).with_name("schema.sql")


def make_pool(database_url: str, max_size: int = 10) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        database_url,
        min_size=1,
        max_size=max_size,
        open=False,
        timeout=5,
        check=AsyncConnectionPool.check_connection,
        kwargs={"autocommit": True, "row_factory": dict_row},
    )


async def migrate(database_url: str) -> None:
    async with await AsyncConnection.connect(database_url) as conn:
        # Lock so that concurrent starts do not race on CREATE.
        await conn.execute("SELECT pg_advisory_xact_lock(727274)")
        await conn.execute(SCHEMA.read_text())


async def _one(pool, sql: str, params=()):
    async with pool.connection() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchone()


async def create_job(pool, video_url, simulate, idempotency_key, max_attempts):
    """Returns (job, created). A repeated idempotency key returns the first job."""
    row = await _one(
        pool,
        """INSERT INTO jobs (video_url, simulate, idempotency_key, max_attempts)
           VALUES (%s, %s, %s, %s)
           ON CONFLICT (idempotency_key) DO NOTHING
           RETURNING *""",
        (video_url, simulate, idempotency_key, max_attempts),
    )
    if row:
        return row, True
    return await _one(pool, "SELECT * FROM jobs WHERE idempotency_key = %s", (idempotency_key,)), False


async def get_job(pool, job_id: UUID):
    return await _one(pool, "SELECT * FROM jobs WHERE id = %s", (job_id,))


async def claim_job(pool, lease_seconds: float):
    """Take one runnable job: due, or abandoned by a dead worker.

    SKIP LOCKED lets many workers claim at once without blocking each other or
    taking the same row. The new lease_token fences off any previous owner.
    """
    return await _one(
        pool,
        """WITH next AS (
               SELECT id, status AS previous_status FROM jobs
               WHERE (status = 'queued' AND run_at <= now())
                  OR (status = 'processing' AND lease_expires_at < now()
                      AND attempts < max_attempts)
               ORDER BY run_at
               LIMIT 1
               FOR UPDATE SKIP LOCKED
           )
           UPDATE jobs SET
               status = 'processing',
               attempts = attempts + 1,
               lease_token = gen_random_uuid(),
               lease_expires_at = now() + make_interval(secs => %s),
               updated_at = now()
           FROM next WHERE jobs.id = next.id
           RETURNING jobs.*, next.previous_status""",
        (lease_seconds,),
    )


async def fail_exhausted(pool) -> list:
    """A job whose worker died on its last attempt must not stay 'processing'."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            """UPDATE jobs SET status = 'failed',
                   error = 'lease expired on final attempt',
                   lease_token = NULL, lease_expires_at = NULL,
                   finished_at = now(), updated_at = now()
               WHERE status = 'processing' AND lease_expires_at < now()
                 AND attempts >= max_attempts
               RETURNING id, attempts"""
        )
        return [(r["id"], r["attempts"]) for r in await cur.fetchall()]


# The functions below only succeed for the current lease holder. A stale worker
# (paused, partitioned) matches no row and its write is discarded.
_OWNED = "WHERE id = %(id)s AND lease_token = %(token)s AND status = 'processing' RETURNING id"


async def _owned_update(pool, set_clause: str, job, **params) -> bool:
    sql = f"UPDATE jobs SET {set_clause}, updated_at = now() {_OWNED}"
    return await _one(pool, sql, {"id": job["id"], "token": job["lease_token"], **params}) is not None


async def heartbeat(pool, job, lease_seconds: float) -> bool:
    return await _owned_update(
        pool, "lease_expires_at = now() + make_interval(secs => %(secs)s)", job, secs=lease_seconds
    )


async def succeed(pool, job, result: dict) -> bool:
    return await _owned_update(
        pool,
        "status = 'succeeded', result = %(result)s, error = NULL,"
        " lease_token = NULL, lease_expires_at = NULL, finished_at = now()",
        job,
        result=Jsonb(result),
    )


async def retry(pool, job, error: str, delay_seconds: float) -> bool:
    return await _owned_update(
        pool,
        "status = 'queued', error = %(error)s, run_at = now() + make_interval(secs => %(delay)s),"
        " lease_token = NULL, lease_expires_at = NULL",
        job,
        error=error,
        delay=delay_seconds,
    )


async def fail(pool, job, error: str) -> bool:
    return await _owned_update(
        pool,
        "status = 'failed', error = %(error)s, lease_token = NULL,"
        " lease_expires_at = NULL, finished_at = now()",
        job,
        error=error,
    )


async def release(pool, job) -> bool:
    """Hand a job back on shutdown without spending an attempt."""
    return await _owned_update(
        pool,
        "status = 'queued', attempts = attempts - 1, run_at = now(),"
        " lease_token = NULL, lease_expires_at = NULL",
        job,
    )
