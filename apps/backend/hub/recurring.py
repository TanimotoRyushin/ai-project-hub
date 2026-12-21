"""Phase 6: recurring tasks, task generation, time summaries and time entry edits."""
import calendar
import json
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from . import entities
from .entities import Spec
from .google import fingerprint, now, record
from .models import HubError, Principal, Text, Workspace
from .records import Row, RowChange, WorkspaceRows
from .tasks import choice, task_fields

RECURRING = Spec("RecurringTasks", "recurring_task", "繰り返し設定", ("template", "weekdays"))
TIME = Spec("TimeEntries", "time_entry", "作業時間")
Unit = Literal["day", "week", "month"]
GroupBy = Literal["day", "week", "month", "project", "task"]
# A missed run backfills at most this many days so a long outage cannot flood the task list.
MAX_BACKFILL_DAYS = 62


class Template(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Text
    description: Annotated[str, Field(max_length=8000)] = ""
    project_id: UUID | None = None
    status_key: Text | None = None
    priority_key: Text | None = None
    estimate_minutes: Annotated[int, Field(strict=True, ge=0)] | None = None
    due_offset_days: Annotated[int, Field(strict=True, ge=0, le=365)] | None = None


class RuleFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit: Unit
    interval: Annotated[int, Field(strict=True, ge=1, le=366)] = 1
    weekdays: Annotated[list[Annotated[int, Field(ge=1, le=7)]], Field(max_length=7)] = []
    anchor_date: date
    end_date: date | None = None

    @model_validator(mode="after")
    def check_rule(self) -> "RuleFields":
        check_rule(self.unit, self.weekdays, self.anchor_date, self.end_date)
        return self


def check_rule(unit: str, weekdays: list[int], anchor: date, end: date | None) -> None:
    if unit != "week" and weekdays:
        raise ValueError("曜日は週単位の繰り返しでのみ指定できます")
    if len(set(weekdays)) != len(weekdays):
        raise ValueError("曜日が重複しています")
    if end and end < anchor:
        raise ValueError("終了日は開始日以降にしてください")


class CreateRecurring(RuleFields):
    name: Text
    template: Template
    enabled: StrictBool = True


class PatchRecurring(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text | None = None
    template: Template | None = None
    unit: Unit | None = None
    interval: Annotated[int, Field(strict=True, ge=1, le=366)] | None = None
    weekdays: Annotated[list[Annotated[int, Field(ge=1, le=7)]], Field(max_length=7)] | None = None
    anchor_date: date | None = None
    end_date: date | None = None
    enabled: StrictBool | None = None

    @model_validator(mode="after")
    def check_patch(self) -> "PatchRecurring":
        if not self.model_fields_set or any(getattr(self, k) is None for k in self.model_fields_set - {"end_date"}):
            raise ValueError("更新項目を確認してください")
        return self


class PatchTime(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_date: date | None = None
    minutes: Annotated[int, Field(strict=True, ge=1, le=1440)] | None = None
    description: Annotated[str, Field(max_length=1000)] | None = None
    archived_at: datetime | None = None

    @model_validator(mode="after")
    def check_patch(self) -> "PatchTime":
        if not self.model_fields_set or any(getattr(self, k) is None for k in self.model_fields_set - {"archived_at"}):
            raise ValueError("更新項目を確認してください")
        if self.archived_at and self.archived_at.utcoffset() is None:
            raise ValueError("タイムゾーンを指定してください")
        return self


def months_between(start: date, day: date) -> int:
    return (day.year - start.year) * 12 + day.month - start.month


def occurs(rule: dict[str, Any], day: date) -> bool:
    anchor = date.fromisoformat(str(rule["anchor_date"]))
    end = rule.get("end_date")
    if day < anchor or (end and day > date.fromisoformat(str(end))):
        return False
    interval = int(rule["interval"])
    if rule["unit"] == "day":
        return (day - anchor).days % interval == 0
    if rule["unit"] == "week":
        weekdays = rule.get("weekdays") or [anchor.isoweekday()]
        weeks = ((day - timedelta(days=day.weekday())) - (anchor - timedelta(days=anchor.weekday()))).days // 7
        return weeks % interval == 0 and day.isoweekday() in weekdays
    months = months_between(anchor, day)
    if months % interval:
        return False
    # Anchor 31 falls on the last day of shorter months (Feb 28/29, Apr 30).
    return day.day == min(anchor.day, calendar.monthrange(day.year, day.month)[1])


def occurrences(rule: dict[str, Any], start: date, end: date) -> Iterator[date]:
    day = start
    while day <= end:
        if occurs(rule, day):
            yield day
        day += timedelta(days=1)


def save_rule(store: WorkspaceRows, workspace: Workspace, actor: Principal, data: CreateRecurring | PatchRecurring,
              key: str | None = None, identifier: UUID | None = None, match: str | None = None) -> dict[str, Any]:
    names = ["RecurringTasks", "Projects", "Settings"] + (["ActivityLogs"] if isinstance(data, CreateRecurring) else [])
    rows = store.read_rows(workspace, names)
    template = data.template
    if template is not None:
        if template.project_id:
            entities.active_project(rows, template.project_id)
        choice(rows["Settings"], "statuses", template.status_key)
        choice(rows["Settings"], "priorities", template.priority_key)
    if isinstance(data, CreateRecurring):
        values = data.model_dump(mode="json") | {"last_evaluated_date": None}
        return entities.create(store, workspace, actor, RECURRING, values, key or "", data.model_dump(mode="json"),
                               rows=rows)
    assert identifier is not None
    previous = entities.checked_previous(workspace, RECURRING, rows["RecurringTasks"], identifier, match)
    current = entities.view(workspace, RECURRING, previous)
    changes = data.model_dump(mode="json", exclude_unset=True)
    merged = current | changes
    try:
        check_rule(merged["unit"], merged["weekdays"] or [], date.fromisoformat(str(merged["anchor_date"])),
                   date.fromisoformat(str(merged["end_date"])) if merged.get("end_date") else None)
    except ValueError as exc:
        raise HubError("invalid_input", 422, str(exc)) from None
    assert match is not None
    return entities.update(store, workspace, actor, RECURRING, previous, changes, match)


def generate(store: WorkspaceRows, workspace: Workspace, actor: Principal | None, target: date,
             run_id: str) -> dict[str, Any]:
    """Create due occurrences up to target. Task IDs derive from rule and date, so reruns never duplicate."""
    rows = store.read_rows(workspace, ["RecurringTasks", "Tasks", "Projects", "Settings", "ActivityLogs"])
    operation = uuid5(workspace.id, f"recurrence/{run_id}")
    request_hash = fingerprint([run_id, target.isoformat()])
    previous = entities.replay(rows, operation, request_hash)
    if previous is not None:
        return previous
    existing = {(row.get("recurring_id"), row.get("occurrence_date")) for row in rows["Tasks"]}
    changes: list[RowChange] = []
    created: list[str] = []
    skipped: list[dict[str, str]] = []
    for row in rows["RecurringTasks"]:
        rule = entities.view(workspace, RECURRING, row)
        if not rule["enabled"]:
            continue
        last = rule.get("last_evaluated_date")
        start = max(date.fromisoformat(str(rule["anchor_date"])),
                    date.fromisoformat(str(last)) + timedelta(days=1) if last else date.min,
                    target - timedelta(days=MAX_BACKFILL_DAYS))
        if start > target:
            continue
        template = Template.model_validate(rule["template"])
        project_ok = template.project_id is None or any(
            p["id"] == str(template.project_id) and not p.get("archived_at") for p in rows["Projects"])
        for day in occurrences(rule, start, target):
            if (rule["id"], day.isoformat()) in existing:
                continue
            if not project_ok:
                skipped.append({"recurring_id": rule["id"], "date": day.isoformat(), "reason": "project_missing"})
                continue
            status = choice(rows["Settings"], "statuses", template.status_key)
            values = task_fields({
                "title": template.title, "description": template.description,
                "project_id": str(template.project_id) if template.project_id else None, "parent_id": None,
                "status_key": status["key"],
                "priority_key": choice(rows["Settings"], "priorities", template.priority_key)["key"],
                "due_date": (day + timedelta(days=template.due_offset_days)).isoformat()
                if template.due_offset_days is not None else None,
                "estimate_minutes": template.estimate_minutes,
                "completed_at": now() if status["completed"] else None, "archived_at": None,
                "recurring_id": rule["id"], "occurrence_date": day.isoformat(), "import_key": None,
            })
            task = record(values, str(uuid5(UUID(rule["id"]), day.isoformat())))
            changes.append(("Tasks", task, None))
            created.append(str(task["id"]))
        values = entities.stored_fields("RecurringTasks", row) | {"last_evaluated_date": target.isoformat()}
        changes.append(("RecurringTasks", record(values, str(row["id"]), row), row))
    result = {"run_id": run_id, "target_date": target.isoformat(), "created_task_ids": created, "skipped": skipped}
    store.save_rows(workspace, changes, entities.event(operation, actor, "recurrence", str(operation), "generate",
                                                        request_hash, after=result))
    return result


def time_entries(workspace: Workspace, rows: dict[str, list[Row]], start: date | None, end: date | None,
                 project_id: UUID | None, task_id: UUID | None, user_id: UUID | None) -> list[dict[str, Any]]:
    from .reports import checked_record

    tasks = {row["id"]: row for row in rows["Tasks"]}
    items = []
    for row in rows["TimeEntries"]:
        if row.get("archived_at"):
            continue
        day = str(row["work_date"])
        if (start and day < start.isoformat()) or (end and day >= end.isoformat()):
            continue
        if task_id and row["task_id"] != str(task_id):
            continue
        if user_id and row["user_id"] != str(user_id):
            continue
        task = tasks.get(row["task_id"])
        if project_id and (task is None or task.get("project_id") != str(project_id)):
            continue
        items.append(checked_record("TimeEntries", row) | {"project_id": task.get("project_id") if task else None})
    return items


def bucket(group_by: GroupBy, entry: dict[str, Any]) -> str:
    day = date.fromisoformat(str(entry["work_date"]))
    if group_by == "day":
        return day.isoformat()
    if group_by == "week":
        return (day - timedelta(days=day.weekday())).isoformat()
    if group_by == "month":
        return day.strftime("%Y-%m")
    if group_by == "project":
        return str(entry.get("project_id") or "none")
    return str(entry["task_id"])


def summary(workspace: Workspace, rows: dict[str, list[Row]], start: date, end: date, group_by: GroupBy,
            project_id: UUID | None, task_id: UUID | None) -> dict[str, Any]:
    if end <= start:
        raise HubError("invalid_input", 422, "終了日は開始日より後にしてください")
    if (end - start).days > 366:
        raise HubError("invalid_input", 422, "集計期間は366日以内にしてください")
    entries = time_entries(workspace, rows, start, end, project_id, task_id, None)
    buckets: dict[str, dict[str, Any]] = {}
    estimated: dict[str, set[str]] = {}
    tasks = {row["id"]: row for row in rows["Tasks"]}
    for entry in entries:
        key = bucket(group_by, entry)
        item = buckets.setdefault(key, {"key": key, "actual_minutes": 0, "estimate_minutes": 0})
        item["actual_minutes"] += int(entry["minutes"])
        # Each task's estimate counts once per bucket, only for task and project grouping.
        if group_by in ("task", "project") and entry["task_id"] not in estimated.setdefault(key, set()):
            estimated[key].add(entry["task_id"])
            item["estimate_minutes"] += int(tasks.get(entry["task_id"], {}).get("estimate_minutes") or 0)
    labels = {row["id"]: row.get("title") for row in rows["Tasks"]} | {row["id"]: row.get("name") for row in rows["Projects"]}
    result = sorted(buckets.values(), key=lambda item: item["key"])
    for item in result:
        if group_by in ("task", "project"):
            item["label"] = labels.get(item["key"], "未分類" if item["key"] == "none" else "不明")
    return {"start_date": start.isoformat(), "end_date": end.isoformat(), "group_by": group_by,
            "buckets": result, "total_minutes": sum(item["actual_minutes"] for item in result)}


def edit_time(store: WorkspaceRows, workspace: Workspace, actor: Principal, role: str, identifier: UUID,
              data: PatchTime, match: str | None) -> dict[str, Any]:
    from .reports import checked_record

    rows = store.read_rows(workspace, ["TimeEntries"])
    previous = entities.find(rows["TimeEntries"], identifier)
    if previous is None or previous.get("archived_at"):
        raise HubError("not_found", 404, "作業時間が見つかりません")
    if role not in ("owner", "admin") and previous["user_id"] != str(actor.user.id):
        raise HubError("forbidden", 403, "本人または管理者だけが変更できます")
    if not match:
        raise HubError("precondition_required", 428, "If-Match が必要です")
    if checked_record("TimeEntries", previous)["etag"] != match:
        raise HubError("conflict", 409, "作業時間が更新されています")
    values = entities.stored_fields("TimeEntries", previous) | data.model_dump(mode="json", exclude_unset=True)
    item = record(values, str(identifier), previous)
    store.save_rows(workspace, [("TimeEntries", item, previous)],
                    entities.event(uuid5(identifier, match), actor, "TimeEntries", str(identifier), "update",
                                   fingerprint(values)))
    return checked_record("TimeEntries", item)


def report_filter(rows: list[Row], kind: str | None, start: date | None, end: date | None) -> list[Row]:
    from .reports import checked_record

    items = []
    for row in rows:
        if row.get("archived_at") or (kind and row["kind"] != kind):
            continue
        if (start and str(row["start_date"]) < start.isoformat()) or (end and str(row["start_date"]) >= end.isoformat()):
            continue
        item = checked_record("Reports", row)
        try:
            item["context"] = json.loads(str(row.get("context") or "null"))
        except ValueError:
            item["context"] = None
        items.append(item)
    return items
