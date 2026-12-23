import asyncio

import pytest

from app import inference, repo, worker


def with_pool(settings, scenario):
    async def main():
        async with repo.make_pool(settings.database_url) as pool:
            await scenario(pool)
    asyncio.run(main())


async def submit(pool, simulate=None):
    job, _ = await repo.create_job(pool, "https://example.com/a.mp4", simulate, None, 3)
    return job["id"]


async def run_until_finished(settings, pool, job_id):
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(settings, stop))
    try:
        async with asyncio.timeout(10):
            while (job := await repo.get_job(pool, job_id))["status"] not in ("succeeded", "failed"):
                await asyncio.sleep(0.02)
        return job
    finally:
        stop.set()
        await task


@pytest.mark.parametrize("simulate,status,attempts,error", [
    (None, "succeeded", 1, None),
    ("flaky", "succeeded", 2, None),
    ("transient_error", "failed", 3, "model server unavailable"),
    ("permanent_error", "failed", 1, "unsupported video codec"),
    ("hang", "failed", 3, "job timed out"),
])
def test_outcomes(settings, simulate, status, attempts, error):
    async def scenario(pool):
        job = await run_until_finished(settings, pool, await submit(pool, simulate))
        assert (job["status"], job["attempts"]) == (status, attempts)
        assert job["lease_token"] is None
        assert job["error"] == error
    with_pool(settings, scenario)


def test_concurrent_claims_never_overlap(settings):
    async def scenario(pool):
        for _ in range(20):
            await submit(pool)
        claimed = await asyncio.gather(*(repo.claim_job(pool, 30) for _ in range(30)))
        ids = [job["id"] for job in claimed if job]
        assert len(ids) == len(set(ids)) == 20
    with_pool(settings, scenario)


def test_crashed_worker_is_recovered_and_fenced(settings):
    async def scenario(pool):
        job_id = await submit(pool)
        dead = await repo.claim_job(pool, 0.1)  # claimed, then the worker "dies"
        await asyncio.sleep(0.2)
        new = await repo.claim_job(pool, 30)
        assert new["id"] == job_id and new["attempts"] == 2
        assert not await repo.succeed(pool, dead, {"stale": True})
        assert await repo.succeed(pool, new, {"ok": True})
        assert (await repo.get_job(pool, job_id))["result"] == {"ok": True}
    with_pool(settings, scenario)


def test_crash_on_final_attempt_ends_failed(settings):
    async def scenario(pool):
        job_id = await submit(pool)
        for _ in range(3):
            assert await repo.claim_job(pool, 0.05)
            await asyncio.sleep(0.1)
        assert await repo.claim_job(pool, 30) is None
        assert await repo.fail_exhausted(pool) == [(job_id, 3)]
        assert (await repo.get_job(pool, job_id))["status"] == "failed"
    with_pool(settings, scenario)


def test_heartbeat_keeps_long_job_owned(settings):
    settings.mock_seconds, settings.job_timeout_seconds = 1.5, 5  # > 0.6s lease

    async def scenario(pool):
        job_id = await submit(pool)
        stop = asyncio.Event()
        workers = [asyncio.create_task(worker.run(settings, stop)) for _ in range(2)]
        await asyncio.sleep(2.2)
        job = await repo.get_job(pool, job_id)
        stop.set()
        await asyncio.gather(*workers)
        assert (job["status"], job["attempts"]) == ("succeeded", 1)
    with_pool(settings, scenario)


def test_shutdown_releases_job_without_spending_attempt(settings):
    async def scenario(pool):
        job_id = await submit(pool, "hang")
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run(settings, stop))
        while (await repo.get_job(pool, job_id))["status"] != "processing":
            await asyncio.sleep(0.02)
        stop.set()
        await task
        job = await repo.get_job(pool, job_id)
        assert (job["status"], job["attempts"]) == ("queued", 0)
    with_pool(settings, scenario)


def test_unexpected_error_is_not_exposed(settings, monkeypatch):
    async def boom(job, seconds):
        raise RuntimeError("secret-token")
    monkeypatch.setattr(inference, "analyze", boom)

    async def scenario(pool):
        job = await run_until_finished(settings, pool, await submit(pool))
        assert job["error"] == "internal error (RuntimeError)"
    with_pool(settings, scenario)


def test_concurrent_duplicate_submissions_create_one_job(settings):
    async def scenario(pool):
        results = await asyncio.gather(*(
            repo.create_job(pool, "https://example.com/a.mp4", None, "same-key", 3) for _ in range(20)
        ))
        assert sum(created for _, created in results) == 1
        assert len({job["id"] for job, _ in results}) == 1
        async with pool.connection() as conn:
            cur = await conn.execute("SELECT count(*) AS n FROM jobs")
            assert (await cur.fetchone())["n"] == 1
    with_pool(settings, scenario)


def test_several_workers_run_each_job_once(settings):
    settings.lease_seconds = 5

    async def scenario(pool):
        ids = [await submit(pool) for _ in range(12)]
        stop = asyncio.Event()
        workers = [asyncio.create_task(worker.run(settings, stop)) for _ in range(3)]
        try:
            async with asyncio.timeout(10):
                while any([(await repo.get_job(pool, i))["status"] != "succeeded" for i in ids]):
                    await asyncio.sleep(0.02)
        finally:
            stop.set()
            await asyncio.gather(*workers)
        assert [(await repo.get_job(pool, i))["attempts"] for i in ids] == [1] * 12
    with_pool(settings, scenario)


def test_failure_logs_carry_transition_and_reason(settings, caplog):
    caplog.set_level("INFO")

    async def scenario(pool):
        job_id = await submit(pool, "permanent_error")
        await run_until_finished(settings, pool, job_id)
        ctx = next(r.ctx for r in caplog.records if r.getMessage() == "job_failed")
        assert (ctx["job_id"], ctx["attempt"]) == (job_id, 1)
        assert (ctx["from_status"], ctx["to_status"]) == ("processing", "failed")
        assert ctx["reason"] == "unsupported video codec"
    with_pool(settings, scenario)
