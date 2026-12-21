from collections import Counter
from datetime import date, datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ValidationError

from .models import HubError
from .records import Row
from .tasks import WorkspaceSettings, checked_fields

Group = Literal["overdue", "today", "in_progress"]


class OpenTask(BaseModel):
    id: UUID
    title: str
    status_key: str
    priority_key: str
    due_date: date | None
    groups: list[Group]
    project_id: UUID | None = None
    project_name: str | None = None


class Dashboard(BaseModel):
    today: date
    timezone: str
    total: int
    completed: int
    overdue: int
    due_today: int
    in_progress: int
    status_counts: dict[str, int]
    settings: WorkspaceSettings
    open_tasks: list[OpenTask]


def summarize(tasks: list[Row], settings: WorkspaceSettings, timezone: str, instant: datetime,
              projects: list[Row] | None = None) -> Dashboard:
    names = {str(row["id"]): str(row.get("name") or "") for row in projects or []}
    today = instant.astimezone(ZoneInfo(timezone)).date()
    priorities = {item.key: item.order for item in settings.priorities}
    statuses: Counter[str] = Counter()
    groups: Counter[Group] = Counter()
    pending: list[OpenTask] = []
    completed = 0
    for row in tasks:
        if row.get("archived_at"):
            continue
        values = checked_fields(row)
        statuses[str(values["status_key"])] += 1
        if values["completed_at"]:
            completed += 1
            continue
        try:
            project = values.get("project_id") or None
            item = OpenTask.model_validate({**values, "id": row["id"], "groups": [], "project_id": project,
                                            "project_name": names.get(str(project)) if project else None})
        except (KeyError, ValidationError):
            raise HubError("conflict", 409, "タスクの内容を確認してください") from None
        if item.due_date and item.due_date < today:
            item.groups.append("overdue")
        elif item.due_date == today:
            item.groups.append("today")
        if item.status_key == "in_progress":
            item.groups.append("in_progress")
        groups.update(item.groups)
        pending.append(item)

    pending.sort(key=lambda t: (t.due_date is None, t.due_date or date.max,
                                -priorities.get(t.priority_key, 0), t.title, t.id))
    return Dashboard(
        today=today, timezone=timezone, total=completed + len(pending), completed=completed,
        overdue=groups["overdue"], due_today=groups["today"], in_progress=groups["in_progress"],
        status_counts=dict(statuses), settings=settings, open_tasks=pending,
    )
