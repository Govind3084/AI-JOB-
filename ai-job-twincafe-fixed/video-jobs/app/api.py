import time
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import AnyUrl, BaseModel, ConfigDict, UrlConstraints
from psycopg import OperationalError
from psycopg_pool import PoolTimeout

from app import repo
from app.config import Settings
from app.logs import setup_logging

log = setup_logging("api")

VideoUrl = Annotated[AnyUrl, UrlConstraints(allowed_schemes=["http", "https", "s3"], max_length=2048)]


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    video_url: VideoUrl
    # Failure injection for demos and tests; rejected unless ALLOW_SIMULATION=true.
    simulate: Literal["flaky", "transient_error", "permanent_error", "hang"] | None = None


class JobResponse(BaseModel):
    id: UUID
    status: Literal["queued", "processing", "succeeded", "failed"]
    video_url: str
    attempts: int
    max_attempts: int
    result: dict | None
    error: str | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with repo.make_pool(settings.database_url) as pool:
            app.state.pool = pool
            yield

    app = FastAPI(title="Video analysis jobs", lifespan=lifespan)

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        request_id = request.headers.get("x-request-id", str(uuid4()))[:64]
        started = time.monotonic()
        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        log.info("http_request", extra={"ctx": {
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status": response.status_code,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }})
        return response

    async def unavailable(request: Request, exc: Exception):
        log.error("database_unavailable", exc_info=exc)
        return JSONResponse({"detail": "database unavailable"}, status_code=503, headers={"Retry-After": "5"})

    app.add_exception_handler(OperationalError, unavailable)
    app.add_exception_handler(PoolTimeout, unavailable)

    @app.post("/jobs", status_code=202, response_model=JobResponse)
    async def submit(
        body: JobRequest,
        request: Request,
        response: Response,
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=200)] = None,
    ):
        if body.simulate and not settings.allow_simulation:
            raise HTTPException(422, "simulate is disabled")
        url = str(body.video_url)
        job, created = await repo.create_job(
            request.app.state.pool, url, body.simulate, idempotency_key, settings.max_attempts
        )
        if not created:
            if (job["video_url"], job["simulate"]) != (url, body.simulate):
                raise HTTPException(409, "Idempotency-Key was already used with a different request")
            response.status_code = 200
        # The URL is not logged: signed URLs carry credentials.
        ctx = {"job_id": job["id"], "attempt": job["attempts"]}
        if created:
            log.info("job_submitted", extra={"ctx": {**ctx, "from_status": None, "to_status": "queued"}})
        else:
            log.info("job_deduplicated", extra={"ctx": {**ctx, "status": job["status"]}})
        response.headers["Location"] = f"/jobs/{job['id']}"
        return job

    @app.get("/jobs/{job_id}", response_model=JobResponse)
    async def status(job_id: UUID, request: Request):
        job = await repo.get_job(request.app.state.pool, job_id)
        if not job:
            raise HTTPException(404, "job not found")
        return job

    @app.get("/healthz")
    async def liveness():
        return {"status": "ok"}

    @app.get("/readyz")
    async def readiness(request: Request):
        async with request.app.state.pool.connection() as conn:
            await conn.execute("SELECT 1 FROM jobs LIMIT 1")
        return {"status": "ready"}

    return app
