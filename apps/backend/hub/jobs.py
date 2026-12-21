"""Signed scheduler requests (Apps Script or Cloud Scheduler) for recurrence and reconcile jobs."""
import hashlib
import hmac
import time
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .models import HubError

JobKind = Literal["recurrence", "reconcile"]
TOLERANCE_SECONDS = 300


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: UUID
    run_id: Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.:-]+$")]
    target_date: date | None = None


def job_key(secret: str, environment: str, workspace_id: UUID, kind: str) -> str:
    """Key limited to one workspace and job kind. The scheduler never holds the environment secret."""
    return hmac.new(secret.encode(), f"job/{environment}/{workspace_id}/{kind}".encode(), hashlib.sha256).hexdigest()


def signature(key: str, timestamp: str, body: bytes) -> str:
    return hmac.new(key.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def verify(secret: str, environment: str, kind: str, workspace_id: UUID, timestamp: str | None,
           provided: str | None, body: bytes, clock: float | None = None) -> None:
    if not timestamp or not provided or not timestamp.isdigit():
        raise HubError("unauthenticated", 401, "ジョブの署名が必要です")
    if abs((clock if clock is not None else time.time()) - int(timestamp)) > TOLERANCE_SECONDS:
        raise HubError("unauthenticated", 401, "ジョブの署名が期限切れです")
    expected = signature(job_key(secret, environment, workspace_id, kind), timestamp, body)
    if not hmac.compare_digest(expected, provided):
        raise HubError("unauthenticated", 401, "ジョブの署名が一致しません")
