"""Worker process: claim, run, record. Run as many replicas as needed."""
import asyncio
import random
import signal
import time

from app import inference, repo
from app.config import Settings
from app.logs import setup_logging

log = setup_logging("worker")


def transition(ctx: dict, from_status: str, to_status: str, reason: str | None = None) -> dict:
    """Log fields for one state change."""
    fields = {**ctx, "from_status": from_status, "to_status": to_status}
    if reason:
        fields["reason"] = reason
    return {"ctx": fields}


def backoff(attempt: int, settings: Settings) -> float:
    """Exponential with jitter, so failed jobs do not all return at once."""
    ceiling = min(settings.retry_max_seconds, settings.retry_base_seconds * 2 ** (attempt - 1))
    return random.uniform(ceiling / 2, ceiling)


async def keep_lease(pool, job, settings: Settings) -> None:
    """Renew the lease while the job runs. Returns only if ownership is lost."""
    deadline = time.monotonic() + settings.lease_seconds
    while True:
        await asyncio.sleep(settings.lease_seconds / 3)
        attempt_started = time.monotonic()
        try:
            async with asyncio.timeout(settings.lease_seconds / 3):
                if not await repo.heartbeat(pool, job, settings.lease_seconds):
                    return
            deadline = attempt_started + settings.lease_seconds
        except Exception:
            log.warning("heartbeat_error", exc_info=True, extra={"ctx": {"job_id": job["id"]}})
            if time.monotonic() >= deadline:
                return


async def process(pool, job: dict, settings: Settings, stop: asyncio.Event) -> None:
    ctx = {"job_id": job["id"], "attempt": job["attempts"]}
    previous = job["previous_status"]
    reclaimed = "lease expired" if previous == "processing" else None
    log.info("job_started", extra=transition(ctx, previous, "processing", reclaimed))
    started = time.monotonic()

    work = asyncio.create_task(
        asyncio.wait_for(inference.analyze(job, settings.mock_seconds), settings.job_timeout_seconds)
    )
    lease = asyncio.create_task(keep_lease(pool, job, settings))
    stopping = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait({work, lease, stopping}, return_when=asyncio.FIRST_COMPLETED)
        if stopping in done and work not in done:
            # Shutting down: give the job a grace period to finish.
            done, _ = await asyncio.wait(
                {work, lease}, timeout=settings.shutdown_grace_seconds, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                if await repo.release(pool, job):
                    log.info("job_released_on_shutdown",
                             extra=transition(ctx, "processing", "queued", "worker shutting down"))
                else:
                    log.warning("stale_result_discarded", extra={"ctx": {**ctx, "reason": "lease no longer owned"}})
                return
        if not work.done():
            # No transition: whoever owns the job now decides its state.
            log.warning("lease_lost", extra={"ctx": {**ctx, "reason": "could not renew lease"}})
            return

        reason = None
        try:
            result = work.result()
        except inference.PermanentError as exc:
            reason = str(exc)
            recorded = await repo.fail(pool, job, reason)
            event, to_status = "job_failed", "failed"
        except Exception as exc:
            if isinstance(exc, TimeoutError):
                reason = "job timed out"
            elif isinstance(exc, inference.TransientError):
                reason = str(exc)
            else:
                # Unknown errors may carry secrets: log them, do not expose them.
                log.error("job_unexpected_error", exc_info=exc, extra={"ctx": ctx})
                reason = f"internal error ({type(exc).__name__})"
            if job["attempts"] < job["max_attempts"]:
                delay = backoff(job["attempts"], settings)
                recorded = await repo.retry(pool, job, reason, delay)
                ctx["retry_in_seconds"] = round(delay, 2)
                event, to_status = "job_retry_scheduled", "queued"
            else:
                recorded = await repo.fail(pool, job, reason)
                event, to_status = "job_failed", "failed"
        else:
            recorded = await repo.succeed(pool, job, result)
            event, to_status = "job_succeeded", "succeeded"

        ctx["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        if recorded:
            log.info(event, extra=transition(ctx, "processing", to_status, reason))
        else:
            log.warning("stale_result_discarded", extra={"ctx": {**ctx, "reason": "lease no longer owned"}})
    finally:
        for task in (work, lease, stopping):
            task.cancel()
        await asyncio.gather(work, lease, stopping, return_exceptions=True)


async def run(settings: Settings, stop: asyncio.Event) -> None:
    async with repo.make_pool(settings.database_url, max_size=3) as pool:
        log.info("worker_started")
        while not stop.is_set():
            job = None
            try:
                for job_id, attempt in await repo.fail_exhausted(pool):
                    log.error("job_failed", extra=transition(
                        {"job_id": job_id, "attempt": attempt}, "processing", "failed", "lease expired on final attempt"))
                job = await repo.claim_job(pool, settings.lease_seconds)
                if job:
                    await process(pool, job, settings, stop)
            except Exception:
                # Usually the database. An unrecorded job is recovered when its lease expires.
                log.exception("worker_loop_error")
                job = None
            if not job:
                try:
                    await asyncio.wait_for(stop.wait(), settings.poll_seconds * random.uniform(0.8, 1.2))
                except TimeoutError:
                    pass
        log.info("worker_stopped")


async def main() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await run(Settings(), stop)


if __name__ == "__main__":
    asyncio.run(main())
