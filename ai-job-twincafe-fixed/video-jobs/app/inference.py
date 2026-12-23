"""Mock video analysis. A real model client would replace `analyze`.

It must be cancellable (the worker enforces a timeout) and safe to run twice
for the same job, because delivery is at-least-once.
"""
import asyncio


class PermanentError(Exception):
    """Retrying cannot help, e.g. unsupported or corrupt video."""


class TransientError(Exception):
    """Worth retrying, e.g. model server overloaded."""


async def analyze(job: dict, seconds: float) -> dict:
    simulate = job["simulate"]
    if simulate == "hang":
        await asyncio.sleep(3600)
    await asyncio.sleep(seconds)
    if simulate == "permanent_error":
        raise PermanentError("unsupported video codec")
    if simulate == "transient_error" or (simulate == "flaky" and job["attempts"] == 1):
        raise TransientError("model server unavailable")
    return {
        "model": "mock-v1",
        "duration_seconds": 42.0,
        "labels": [{"name": "person", "confidence": 0.97}, {"name": "car", "confidence": 0.81}],
    }
