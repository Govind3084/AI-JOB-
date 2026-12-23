import os
from dataclasses import dataclass, field


def _env(name: str, default: str):
    return field(default_factory=lambda: os.getenv(name, default))


@dataclass
class Settings:
    database_url: str = _env("DATABASE_URL", "postgresql://jobs:jobs@localhost:5432/jobs")
    max_attempts: int = field(default_factory=lambda: int(os.getenv("MAX_ATTEMPTS", "3")))
    lease_seconds: float = field(default_factory=lambda: float(os.getenv("LEASE_SECONDS", "30")))
    job_timeout_seconds: float = field(default_factory=lambda: float(os.getenv("JOB_TIMEOUT_SECONDS", "120")))
    retry_base_seconds: float = field(default_factory=lambda: float(os.getenv("RETRY_BASE_SECONDS", "2")))
    retry_max_seconds: float = field(default_factory=lambda: float(os.getenv("RETRY_MAX_SECONDS", "60")))
    poll_seconds: float = field(default_factory=lambda: float(os.getenv("POLL_SECONDS", "0.5")))
    shutdown_grace_seconds: float = field(default_factory=lambda: float(os.getenv("SHUTDOWN_GRACE_SECONDS", "20")))
    mock_seconds: float = field(default_factory=lambda: float(os.getenv("MOCK_INFERENCE_SECONDS", "2")))
    allow_simulation: bool = field(default_factory=lambda: os.getenv("ALLOW_SIMULATION", "false").lower() == "true")
