import asyncio
import os

import psycopg
import pytest

from app import repo
from app.config import Settings

URL = os.getenv("TEST_DATABASE_URL", "postgresql://jobs:jobs@localhost:5432/jobs_test")


@pytest.fixture
def settings():
    """Fresh table for each test. WARNING: truncates the test database."""
    asyncio.run(repo.migrate(URL))
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("TRUNCATE jobs")
    return Settings(
        database_url=URL, max_attempts=3, lease_seconds=0.6, job_timeout_seconds=1,
        retry_base_seconds=0.05, retry_max_seconds=0.1, poll_seconds=0.02,
        shutdown_grace_seconds=0.1, mock_seconds=0.05, allow_simulation=True,
    )
