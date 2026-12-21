import json
from datetime import date, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from .google import fingerprint, now, record, unique
from .models import HubError, Principal, Text, Workspace
from .records import Row, WorkspaceRows
from .tasks import checked_fields
from .schema import WORKSPACE_TABS

Kind = Literal["daily", "weekly"]


UNASSIGNED = "プロジェクト未所属"
STATE_LABELS = {"done": "完了", "in_progress": "進行中"}


class ReportItem(BaseModel):
    title: str
    state: Literal["done", "in_progress"]


class ProjectGroup(BaseModel):
    project_id: UUID | None
    name: str
    items: list[ReportItem]


class Context(BaseModel):
    kind: Kind
    start_date: date
    end_date: date
    completed: list[str]
    in_progress: list[str]
    work: list[str]
    unresolved: list[str]
    next_actions: list[str]
    actual_minutes: int
    projects: list[ProjectGroup] = []
    draft: str = ""
    counts_hash: str


def draft(groups: list[ProjectGroup]) -> str:
    """Report body grouped by project: completed in the period first, then tasks in progress."""
    if not groups:
        return "対象のタスクはありません。\n"
    blocks = [f"{group.name}:\n" + "\n".join(f" - {item.title}【{STATE_LABELS[item.state]}】" for item in group.items)
              for group in groups]
    return "\n\n".join(blocks) + "\n"


def project_groups(rows: dict[str, list[Row]], done: list[tuple[str, str, str | None]],
                   active: list[tuple[str, str | None]]) -> list[ProjectGroup]:
    """Projects in sheet order (creation order), unassigned tasks last."""
    order = [str(row["id"]) for row in rows.get("Projects", [])]
    names = {str(row["id"]): str(row.get("name") or "") for row in rows.get("Projects", [])}
    items: dict[str | None, list[ReportItem]] = {}
    for _, title, project in sorted(done):
        items.setdefault(project if project in names else None, []).append(ReportItem(title=title, state="done"))
    for title, project in active:
        items.setdefault(project if project in names else None, []).append(ReportItem(title=title, state="in_progress"))
    keys = [key for key in order if key in items] + ([None] if None in items else [])
    return [ProjectGroup(project_id=UUID(key) if key else None, name=names[key] if key else UNASSIGNED,
                         items=items[key]) for key in keys]


class EditReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Text
    body: str = Field(min_length=1, max_length=16000)


class SaveReport(EditReport):
    model_config = ConfigDict(extra="forbid")
    kind: Kind
    start_date: date
    counts_hash: str


class LogTime(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: UUID
    work_date: date
    minutes: int = Field(strict=True, ge=1, le=1440)
    description: str = Field(default="", max_length=1000)


def context(workspace: Workspace, rows: dict[str, list[Row]], kind: Kind, start: date) -> Context:
    try:
        end = start + timedelta(days=1 if kind == "daily" else 7)
    except OverflowError:
        raise HubError("invalid_input", 422, "日付を確認してください") from None
    done, active, overdue, upcoming = [], [], [], []
    done_items: list[tuple[str, str, str | None]] = []
    active_items: list[tuple[str, str | None]] = []
    titles = {}
    zone = ZoneInfo(workspace.timezone)
    for task in rows["Tasks"]:
        titles[task["id"]] = task["title"]
        if task.get("archived_at"):
            continue
        fields = checked_fields(task)
        if fields["completed_at"]:
            day = datetime.fromisoformat(str(fields["completed_at"])).astimezone(zone).date()
            if start <= day < end:
                done.append(str(fields["title"]))
                done_items.append((str(fields["completed_at"]), str(fields["title"]), fields.get("project_id") or None))
        else:
            if fields["status_key"] == "in_progress":
                active.append(str(fields["title"]))
                active_items.append((str(fields["title"]), fields.get("project_id") or None))
            due = fields.get("due_date")
            if due:
                (overdue if str(due) < end.isoformat() else upcoming).append(f"{due} {fields['title']}")
    work = []
    minutes = 0
    for entry in rows["TimeEntries"]:
        checked_record("TimeEntries", entry)
        if entry.get("archived_at") or not start.isoformat() <= str(entry["work_date"]) < end.isoformat():
            continue
        minutes += int(str(entry["minutes"]))
        title = titles.get(entry["task_id"], "不明なタスク")
        work.append(f"{entry['work_date']} {title} {entry['minutes']}分 {entry.get('description') or ''}".strip())
    work.sort()
    overdue.sort()
    upcoming.sort()
    groups = project_groups(rows, done_items, active_items)
    grouping = [[group.name, [item.title for item in group.items]] for group in groups]
    return Context(kind=kind, start_date=start, end_date=end, completed=done, in_progress=active,
                   work=work, unresolved=overdue, next_actions=upcoming[:10], actual_minutes=minutes,
                   projects=groups, draft=draft(groups),
                   counts_hash=fingerprint([kind, start.isoformat(), done, active, work, minutes, overdue, upcoming[:10],
                                            grouping]))


def checked_record(tab: str, row: Row) -> Row:
    values = {field: row.get(field) for field in WORKSPACE_TABS[tab][5:]}
    if tab == "TimeEntries" and values["description"] is None:
        values["description"] = ""
    if fingerprint(values) != row["content_hash"]:
        raise HubError("conflict", 409, "保存された記録が直接編集されています")
    return {**row, "etag": '"' + fingerprint([row["id"], row["version"], row["content_hash"]]) + '"'}


def edit_report(store: WorkspaceRows, workspace: Workspace, actor: Principal, role: str, identifier: UUID,
                data: EditReport, match: str | None) -> Row:
    row = unique(store.read_rows(workspace, ["Reports"])["Reports"], "id", str(identifier))
    if not row or row.get("archived_at"):
        raise HubError("not_found", 404, "報告が見つかりません")
    if role not in ("owner", "admin") and row["author_id"] != str(actor.user.id):
        raise HubError("forbidden", 403, "この報告を編集する権限がありません")
    if not match:
        raise HubError("precondition_required", 428, "If-Match が必要です")
    if checked_record("Reports", row)["etag"] != match:
        raise HubError("conflict", 409, "報告が変更されました。入力を控えて再取得してください")
    values = {field: row.get(field) for field in WORKSPACE_TABS["Reports"][5:]}
    values.update(data.model_dump())
    saved = record(values, str(identifier), row)
    event = record({"operation_id": str(uuid5(identifier, match)), "actor_id": str(actor.user.id),
                    "source": actor.source, "entity_type": "Reports", "entity_id": str(identifier),
                    "action": "update", "request_hash": fingerprint(values)})
    store.save_rows(workspace, [("Reports", saved, row)], event)
    return checked_record("Reports", saved)


def save(store: WorkspaceRows, workspace: Workspace, actor: Principal, data: SaveReport | LogTime, key: str) -> Row:
    report = isinstance(data, SaveReport)
    tab = "Reports" if report else "TimeEntries"
    op = uuid5(workspace.id, f"{actor.user.id}/{tab}/{key}")
    digest = fingerprint(data.model_dump(mode="json"))
    rows = store.read_rows(workspace, ["Tasks", "Projects", "TimeEntries", "ActivityLogs"] + (["Reports"] if report else []))
    previous = unique(rows[tab], "id", str(op))
    if previous:
        event = unique(rows["ActivityLogs"], "operation_id", str(op))
        if not event or event["request_hash"] != digest:
            raise HubError("conflict", 409, "再送内容が一致しません")
        return checked_record(tab, previous)
    values: Row = data.model_dump(mode="json")
    if isinstance(data, SaveReport):
        stats = context(workspace, rows, data.kind, data.start_date)
        if values.pop("counts_hash") != stats.counts_hash:
            raise HubError("preview_stale", 409, "集計が変わりました。本文を控えて再集計してください")
        values.update(author_id=str(actor.user.id), end_date=stats.end_date.isoformat(), project_id=None,
                      generated_at=now(), context=json.dumps({"completed": len(stats.completed),
                      "in_progress": len(stats.in_progress), "actual_minutes": stats.actual_minutes}))
    else:
        task = unique(rows["Tasks"], "id", str(data.task_id))
        if not task or task.get("archived_at"):
            raise HubError("not_found", 404, "タスクが見つかりません")
        checked_fields(task)
        values["user_id"] = str(actor.user.id)
    values["archived_at"] = None
    row = record(values, str(op))
    event = record({"operation_id": str(op), "actor_id": str(actor.user.id), "source": actor.source,
                    "entity_type": tab, "entity_id": str(op), "action": "create", "request_hash": digest})
    store.save_rows(workspace, [(tab, row, None)], event)
    return checked_record(tab, row)
