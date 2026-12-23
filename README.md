# AI Video Job Processing Backend

An asynchronous video-analysis backend built with FastAPI, PostgreSQL, and Docker Compose.

The service accepts video-analysis requests, processes them through independent background workers, and provides APIs to retrieve job status and results.

The implementation focuses on reliable job execution, concurrency control, failure recovery, and database consistency. AI inference is mocked to keep the exercise focused on backend engineering.

## Quick Review

```bash
cd ai-job-twincafe-fixed/video-jobs
docker compose up --build -d

curl -X POST http://localhost:8000/jobs \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-1" \
  -d '{"video_url":"https://example.com/video.mp4"}'

# Tests (the test database is created once)
docker compose exec -T db psql -U jobs -d postgres -c "CREATE DATABASE jobs_test;"
docker compose run --rm --no-deps --user root -v "${PWD}:/src:ro" -w /src -e TEST_DATABASE_URL=postgresql://jobs:jobs@db:5432/jobs_test api sh -c "pip install -r requirements-dev.txt && python -m pytest -v -p no:cacheprovider"
```

**Safe job claiming:** a worker claims one job in a single statement using `FOR UPDATE SKIP LOCKED`, so concurrent workers get different rows. Each claim sets a new lease token, and only the current token holder can write the outcome.

## 1. System Architecture

```mermaid
flowchart TD
    A[Client / Swagger UI] -->|POST /jobs| B[FastAPI]
    A -->|GET /jobs/id| B

    B -->|Create and retrieve jobs| C[(PostgreSQL)]

    C -->|Atomic claim| D[Worker 1]
    C -->|Atomic claim| E[Worker 2]

    D --> F[Mock AI Inference]
    E --> F

    F -->|Success| G[Store Results]
    F -->|Retryable Failure| H[Exponential Backoff]
    F -->|Permanent Failure| I[Mark Failed]

    G --> C
    H --> C
    I --> C
```

PostgreSQL serves as both the persistent job store and the job queue. The API and workers run as separate processes, allowing them to scale independently.

## 2. Key Features

- Asynchronous job submission and processing
- Independent background workers
- PostgreSQL-backed job queue
- Atomic job claiming
- Database-level idempotency
- Bounded retries with exponential backoff and jitter
- Per-attempt execution timeouts
- Worker crash recovery using renewable leases
- Stale worker result protection
- Graceful worker shutdown
- Structured JSON logging
- Health and readiness endpoints
- Automated integration tests

## 3. Technology Stack

| Component | Technology |
|---|---|
| Language | Python 3.13 |
| API Framework | FastAPI |
| Database | PostgreSQL 16 |
| Database Driver | Psycopg 3 |
| Concurrency | asyncio |
| Containerization | Docker |
| Service Orchestration | Docker Compose |
| Testing | Pytest |
| API Documentation | Swagger UI |

## 4. Quick Start

### Prerequisites

- Docker Desktop or Docker Engine
- Docker Compose v2
- Git

### Clone the repository

```bash
git clone https://github.com/Govind3084/AI-JOB-.git
cd AI-JOB-/ai-job-twincafe-fixed/video-jobs
```

### Start the application

```bash
docker compose up --build -d
```

### Verify running services

```bash
docker compose ps
```

The deployment starts:

- One FastAPI service
- One PostgreSQL database
- Two independent workers
- One database migration service

The migration service exits successfully after initializing the schema.

### Access the application

| Service | URL |
|---|---|
| Swagger UI | http://localhost:8000/docs |
| API Documentation | http://localhost:8000/redoc |
| Liveness | http://localhost:8000/healthz |
| Readiness | http://localhost:8000/readyz |

## 5. API Usage

### Submit a job

**POST /jobs**

```bash
curl -X POST http://localhost:8000/jobs \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: video-demo-001" \
  -d '{"video_url":"https://example.com/video.mp4"}'
```

### Example Response — 202 Accepted

```json
{
  "id": "e0f31925-40c2-4077-a110-498604de75b6",
  "status": "queued",
  "video_url": "https://example.com/video.mp4",
  "attempts": 0,
  "max_attempts": 3,
  "result": null,
  "error": null,
  "created_at": "2026-12-23T19:25:04Z",
  "updated_at": "2026-12-23T19:25:04Z",
  "finished_at": null
}
```

The API returns immediately after persisting the job. Processing continues independently in the background.

### Retrieve job status

**GET /jobs/{job_id}**

Replace the example UUID with the ID returned by the submission endpoint.

```bash
curl http://localhost:8000/jobs/e0f31925-40c2-4077-a110-498604de75b6
```

### Example Response — 200 OK

```json
{
  "id": "e0f31925-40c2-4077-a110-498604de75b6",
  "status": "succeeded",
  "video_url": "https://example.com/video.mp4",
  "attempts": 1,
  "max_attempts": 3,
  "result": {
    "model": "mock-v1",
    "labels": [
      {
        "name": "person",
        "confidence": 0.97
      },
      {
        "name": "car",
        "confidence": 0.81
      }
    ],
    "duration_seconds": 42
  },
  "error": null,
  "created_at": "2026-12-23T19:25:04Z",
  "updated_at": "2026-12-23T19:25:06Z",
  "finished_at": "2026-12-23T19:25:06Z"
}
```

The inference results are simulated. The service does not download or analyze actual video content.

### HTTP Status Codes

| Code | Description |
|---|---|
| 200 | Successful retrieval or idempotent replay |
| 202 | New job accepted |
| 404 | Job not found |
| 409 | Idempotency key reused with different input |
| 422 | Invalid request |
| 503 | Database unavailable |

## 6. Job Lifecycle

```mermaid
stateDiagram-v2
    [*] --> Queued
    Queued --> Processing: Worker claims job
    Processing --> Succeeded: Inference completed
    Processing --> Queued: Retryable error
    Processing --> Queued: Graceful release
    Processing --> Processing: Expired lease reclaimed
    Processing --> Failed: Permanent error
    Processing --> Failed: Attempts exhausted
    Succeeded --> [*]
    Failed --> [*]
```

| State | Description |
|---|---|
| queued | Waiting for an eligible worker |
| processing | Claimed by a worker |
| succeeded | Completed successfully |
| failed | Terminal failure |

## 7. Concurrency Control

### Atomic Job Claiming

Workers claim jobs using PostgreSQL row-level locking with:

```sql
SELECT ...
FOR UPDATE SKIP LOCKED
```

The selection and update are performed within a single atomic database statement.

When multiple workers attempt to claim jobs simultaneously, locked rows are skipped, allowing other workers to claim different eligible jobs.

The claim operation:

1. Selects an eligible job.
2. Locks the selected row.
3. Changes its status to processing.
4. Increments the attempt counter.
5. Generates a unique lease token.
6. Sets a lease expiration timestamp.

The database transaction completes before inference begins, avoiding long-running database locks during processing.

### Worker Leases and Heartbeats

Each worker receives a unique ownership token when claiming a job.

- Default lease duration: 30 seconds
- Workers periodically renew active leases.
- Expired leases allow eligible jobs to be reclaimed.
- Completion updates require the current lease token.

An older worker cannot overwrite the result after another worker has reclaimed the job.

### Delivery Guarantees

The system provides at-least-once processing semantics.

A worker crash or lease expiration may cause inference to execute more than once. Lease-token checks protect persisted results against stale workers.

A production inference service should support idempotent operations for external side effects.

## 8. Idempotency

Clients can submit an optional `Idempotency-Key` header.

```http
Idempotency-Key: video-demo-001
```

Idempotency is enforced at the database layer through a unique constraint.

```sql
idempotency_key TEXT UNIQUE
```

Job insertion uses PostgreSQL conflict handling:

```sql
INSERT INTO jobs (...)
VALUES (...)
ON CONFLICT (idempotency_key) DO NOTHING
RETURNING *;
```

| Scenario | Behaviour |
|---|---|
| New key | Creates a new job |
| Same key and same payload | Returns the existing job |
| Same key and different payload | Returns HTTP 409 |
| No key supplied | Creates a new job |

The database constraint also protects against concurrent duplicate submissions.

## 9. Retry and Failure Handling

Failures are classified according to whether another attempt could succeed.

| Failure Type | Behaviour |
|---|---|
| Temporary inference failure | Retry with backoff |
| Permanent inference failure | Fail immediately |
| Execution timeout | Retry within attempt limit |
| Worker crash | Recover after lease expiration |
| Maximum attempts exhausted | Mark as failed |

### Retry Policy

- Maximum attempts: 3, including the initial attempt
- Exponential backoff
- Randomized jitter
- Configurable maximum delay
- Persistent retry scheduling in PostgreSQL

Backoff reduces repeated pressure on unavailable services. Jitter reduces the likelihood of multiple workers retrying simultaneously.

## 10. Timeout Handling

Each inference attempt has a configurable execution timeout.

The default timeout is 120 seconds.

Inference execution is bounded using:

```python
asyncio.wait_for(
    inference.analyze(job, settings.mock_seconds),
    settings.job_timeout_seconds
)
```

When an attempt exceeds its timeout:

1. Cancellation is requested for the inference coroutine.
2. The timeout reason is recorded.
3. The job is rescheduled if attempts remain.
4. The job enters the failed state when attempts are exhausted.
5. Associated background tasks are cancelled and awaited.

The mock inference implementation supports cooperative cancellation.

External inference services would require their own cancellation or idempotency mechanisms to prevent orphaned remote work.

## 11. Failure Simulation

The local Docker Compose environment enables controlled failure simulation.

### Successful processing

```json
{
  "video_url": "https://example.com/video.mp4"
}
```

### Temporary failure followed by recovery

```json
{
  "video_url": "https://example.com/video.mp4",
  "simulate": "flaky"
}
```

### Permanent failure

```json
{
  "video_url": "https://example.com/video.mp4",
  "simulate": "permanent_error"
}
```

### Retry exhaustion

```json
{
  "video_url": "https://example.com/video.mp4",
  "simulate": "transient_error"
}
```

### Timeout simulation

```json
{
  "video_url": "https://example.com/video.mp4",
  "simulate": "hang"
}
```

### Expected Results

| Simulation | Final Status | Attempts |
|---|---|---:|
| Default | succeeded | 1 |
| flaky | succeeded | 2 |
| permanent_error | failed | 1 |
| transient_error | failed | 3 |
| hang | failed | 3 |

Use a different idempotency key for each independent scenario.

## 12. Structured Logging

Application and worker logs use structured JSON events.

Worker lifecycle events include:

- `worker_started`
- `job_started`
- `job_succeeded`
- `job_retry_scheduled`
- `job_failed`
- `lease_lost`
- `stale_result_discarded`
- `worker_stopped`

### Example Retry Event

```json
{
  "ts": "2026-12-23T19:25:06Z",
  "level": "INFO",
  "service": "worker",
  "event": "job_retry_scheduled",
  "job_id": "f5c94683-f5bd-42ca-8522-c086c28a6586",
  "attempt": 1,
  "from_status": "processing",
  "to_status": "queued",
  "reason": "model server unavailable",
  "retry_in_seconds": 1.5,
  "elapsed_ms": 2000
}
```

### View worker logs

```bash
docker compose logs -f worker
```

### View API logs

```bash
docker compose logs -f api
```

Job IDs and attempt numbers help correlate processing events across workers.

Logs for state changes include `from_status` and `to_status`. Retries, failures, releases and reclaimed jobs also include a `reason`. `lease_lost` and `stale_result_discarded` change no state, so they carry only a reason.

## 13. Automated Testing

The test suite uses Pytest and a real PostgreSQL database.

### Test Coverage

| Test Scenario | Coverage |
|---|---|
| Job submission and retrieval | API integration |
| Duplicate submission | Idempotency |
| Invalid input | Request validation |
| Successful inference | Worker execution |
| Temporary failure | Retry recovery |
| Permanent failure | Immediate termination |
| Retry exhaustion | Bounded attempts |
| Timeout handling | Execution cancellation |
| Concurrent job claiming | Worker coordination |
| Concurrent duplicate submission | Database-level idempotency |
| Several running workers | Each job processed once |
| Failure logging | Transition and reason fields |
| Worker crash | Lease recovery |
| Stale worker completion | Ownership protection |
| Lease renewal | Heartbeat |
| Graceful shutdown | Job release |
| Unexpected errors | Error sanitization |

### Run Tests Using Docker

Run the following commands from the `video-jobs` directory after starting Docker Compose.

Create a dedicated test database once:

```bash
docker compose exec -T db psql -U jobs -d postgres -c "CREATE DATABASE jobs_test;"
```

Run the automated tests from Bash or PowerShell:

```bash
docker compose run --rm --no-deps --user root -v "${PWD}:/src:ro" -w /src -e TEST_DATABASE_URL=postgresql://jobs:jobs@db:5432/jobs_test api sh -c "pip install -r requirements-dev.txt && python -m pytest -v -p no:cacheprovider"
```

### Run Tests Locally

With Python 3.13 and a separate PostgreSQL test database available:

```bash
pip install -r requirements-dev.txt
```

Linux / macOS:

```bash
export TEST_DATABASE_URL=postgresql://jobs:jobs@localhost:5432/jobs_test
python -m pytest -v
```

Windows PowerShell:

```powershell
$env:TEST_DATABASE_URL="postgresql://jobs:jobs@localhost:5432/jobs_test"
python -m pytest -v
```

The local commands require PostgreSQL to be accessible directly from the host. The default Compose configuration keeps PostgreSQL inside the Docker network.

**Warning:** The test fixtures truncate the jobs table before each test. Always use a dedicated test database.

### Concurrent Worker Test

The concurrency test creates 20 jobs and issues 30 concurrent claim requests.

It verifies that each successfully claimed job has a distinct ID, protecting against overlapping ownership during simultaneous claims.

## 14. Manual Verification

The following scenarios were exercised through the Swagger UI.

| Scenario | Observed Result | Status |
|---|---|---|
| Job submission | HTTP 202 | Passed |
| Job retrieval | HTTP 200 | Passed |
| Asynchronous execution | Queued to terminal state | Passed |
| Temporary failure | Success on attempt 2 | Passed |
| Permanent failure | Failure on attempt 1 | Passed |
| Retry exhaustion | Failure on attempt 3 | Passed |
| Timeout handling | Failure after 3 timeouts | Passed |
| Duplicate submission | Same job ID returned | Passed |

### Example Timeout Result

```json
{
  "id": "603598e9-d925-4d6b-b917-74bad12d3985",
  "status": "failed",
  "attempts": 3,
  "max_attempts": 3,
  "result": null,
  "error": "job timed out",
  "created_at": "2026-12-23T19:30:52.961986Z",
  "finished_at": "2026-12-23T19:36:58.946525Z"
}
```

The manual verification results are separate from the automated integration test suite.

## 15. Worker Crash Recovery

Submit a job using the `hang` simulation and wait until its status becomes `processing`.

Stop the workers abruptly:

```bash
docker compose kill worker
```

Restart them:

```bash
docker compose up -d worker
```

Monitor the logs:

```bash
docker compose logs -f worker
```

After lease expiration, an eligible job can be reclaimed by another worker.

If the previous worker later attempts to persist a result, its outdated lease token prevents the update.

## 16. Scaling Workers

Additional workers can be started without changing the API service.

```bash
docker compose up -d --scale worker=4
```

Verify the running containers:

```bash
docker compose ps
```

Workers coordinate through PostgreSQL without requiring shared in-memory state.

## 17. Design Decisions and Tradeoffs

### PostgreSQL as a Queue

**Benefits**

- Transactional consistency between job creation and queueing
- Fewer infrastructure dependencies
- Durable job state
- Simplified local deployment
- Database-enforced concurrency control

**Tradeoffs**

- Polling introduces database overhead.
- High worker counts increase connection usage.
- Frequent job updates create additional database maintenance work.
- Queue throughput depends on database performance.

For the scope of this exercise, PostgreSQL provides a practical balance between simplicity and reliability.

### Independent Workers

Separating inference from the API keeps request handling responsive and allows processing capacity to scale independently.

This introduces additional coordination requirements, including leases, retries, and crash recovery.

### Mock AI Inference

Mock inference makes failure scenarios reproducible without requiring GPU resources, external APIs, or large model downloads.

The inference interface can be replaced with a real video-analysis service.

### At-Least-Once Processing

Recovering jobs after worker failures improves availability, but repeated execution remains possible.

Lease-token validation protects database results. External operations must independently support safe retries.

## 18. Production Scaling Strategy

As workload increases, the architecture could evolve through the following improvements.

### Message Broker

Introduce RabbitMQ or Amazon SQS when database polling becomes a measured bottleneck.

Use a transactional outbox to maintain consistency between database writes and message publication.

### Object Storage

Store video files in Amazon S3 or equivalent object storage and pass references through the job-processing system.

### Autoscaling

Scale worker replicas using:

- Queue depth
- Oldest pending job age
- Processing latency
- Worker utilization
- GPU utilization

### Observability

Introduce:

- Prometheus metrics
- Grafana dashboards
- OpenTelemetry distributed tracing
- Centralized structured log aggregation
- Alerts for excessive retries and expired leases

### Database Optimization

- Monitor slow queries and connection pool usage.
- Optimize indexes using execution plans.
- Archive completed jobs according to retention requirements.
- Monitor table growth and autovacuum activity.

### Security

Before exposing the service publicly:

- Add authentication and authorization.
- Scope idempotency keys by tenant.
- Introduce rate limiting.
- Disable failure simulation.
- Use managed secrets.
- Validate video sources before enabling real downloads.

## 19. Project Structure

```text
AI-JOB-TWINCAFE/
├── README.md
└── video-jobs/
    ├── app/
    │   ├── __init__.py
    │   ├── api.py
    │   ├── config.py
    │   ├── inference.py
    │   ├── logs.py
    │   ├── migrate.py
    │   ├── repo.py
    │   ├── schema.sql
    │   └── worker.py
    ├── tests/
    │   ├── conftest.py
    │   ├── test_api.py
    │   └── test_worker.py
    ├── Dockerfile
    ├── docker-compose.yml
    ├── requirements.txt
    ├── requirements-dev.txt
    ├── pytest.ini
    └── README.md
```

## 20. Useful Commands

### Inspect database records

```bash
docker compose exec db psql -U jobs -d jobs
```

```sql
SELECT id, status, attempts, error
FROM jobs
ORDER BY created_at DESC;
```

### View job statistics

```sql
SELECT status, COUNT(*)
FROM jobs
GROUP BY status;
```

### View all service logs

```bash
docker compose logs -f
```

### Stop the application

```bash
docker compose down
```

PostgreSQL data is retained through a persistent Docker volume.

## Author

**Govindha Rajulu E**

B.E. Computer Science and Engineering (IoT)

[GitHub Profile](https://github.com/Govind3084)
