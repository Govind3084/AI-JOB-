# Video analysis job service

An HTTP API accepts video-analysis jobs; separate workers process them asynchronously. PostgreSQL is both the system of record and the queue. Inference is mocked.

## Run

```bash
docker compose up --build

curl -i -X POST localhost:8000/jobs \
  -H 'content-type: application/json' \
  -H 'Idempotency-Key: demo-1' \
  -d '{"video_url": "https://example.com/a.mp4"}'

curl localhost:8000/jobs/<id>
```

Interactive API docs: http://localhost:8000/docs

To see failure handling, add `"simulate"` to the request body: `flaky` (fails once, then succeeds), `transient_error` (retries, then fails), `permanent_error` (fails immediately) or `hang` (times out on each attempt).

To see crash recovery, run `docker compose kill worker` while a job is `processing`, then `docker compose up -d worker`. The job is picked up again when its lease expires (30 s).

## Test

```bash
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://user:pass@localhost:5432/jobs_test pytest
```

The tests need a real PostgreSQL database and **truncate its `jobs` table**.

## Architecture

```
client -> API -> PostgreSQL <- workers (N replicas) -> inference (mock)
```

```
queued -> processing -> succeeded
              |-------> queued   (retryable error, exponential backoff with jitter)
              |-------> failed   (permanent error, or attempts exhausted)
```

| Failure | Handling |
|---|---|
| Two workers claim at once | `FOR UPDATE SKIP LOCKED` gives each a different row |
| Worker crashes mid-job | Its lease expires and another worker reclaims the job |
| Stale worker finishes late | Writes require the current `lease_token`, so they are discarded |
| Job outlasts the lease | A heartbeat renews it |
| Inference hangs | Per-attempt timeout |
| Job repeatedly kills its worker | Attempts are counted at claim time, so it ends `failed` |
| Worker is redeployed | On SIGTERM it finishes within a grace period, or releases the job without spending an attempt |
| Client retries a submit | `Idempotency-Key` returns the original job; reuse with a different body gets 409 |
| Database is unavailable | API returns 503; workers keep polling |

Claims are short transactions. No transaction or row lock is held while inference runs.

**Delivery is at-least-once, not exactly-once.** A worker can finish inference and die before saving the result, and the job then runs again. A real inference step must tolerate that, for example by writing outputs under a key derived from the job ID.

## Tradeoffs

- **PostgreSQL as the queue, not Redis, RabbitMQ or SQS.** One system to run, and job state and queue state cannot disagree. The cost is polling load, table churn and a throughput ceiling.
- **Polling.** Simple, at the price of up to about 0.5 s pickup latency and idle queries. `LISTEN/NOTIFY` could reduce both, with polling kept as a fallback.
- **One job per worker process.** Easy to reason about and to scale with replicas, but wasteful if inference is a remote, I/O-bound call.
- **Cooperative timeout.** It cancels async code only. CPU or GPU inference that blocks the event loop would also stall the heartbeat, so it should run in a subprocess or a separate model server.
- **Schema as one idempotent SQL file.** A real service needs versioned migrations (e.g. Alembic).

## Not production-ready yet

- No authentication, rate limits or per-tenant quotas.
- `video_url` is only checked for scheme. Code that actually fetches it must block private and metadata addresses (SSRF).
- Logs only: no metrics, tracing or alerts. I would start with queue depth, age of the oldest queued job, attempt failure rate, job latency and lease expiries.
- No retention policy for finished jobs, and no tool to replay failed ones.

## Scaling, in order

1. **Measure** queue age and claim-query latency to find the real limit. With slow inference, it is likely to be worker capacity before the database.
2. **Add workers** and autoscale on queue age. Watch database connections and add PgBouncer if needed.
3. **Run several jobs per worker** where inference is I/O-bound, with a concurrency limit that protects the model server.
4. **Separate queues** for long and short videos or per tenant, so one customer cannot starve others.
5. **Tune the table:** archive finished rows, adjust autovacuum, and check the claim query plan under backlog, since it combines two conditions and sorts.
6. **Move dispatch to a broker** once polling is a measured bottleneck. PostgreSQL stays the source of truth, with a transactional outbox so a job cannot be saved without being published. Consumers still need the lease-token check because brokers redeliver.

Videos should be uploaded to object storage directly, with only references passing through this service.
