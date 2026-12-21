"""Migrate the 9-column task sheet (タスク一覧) into projects and tasks.

The タスク column becomes a project and TODO becomes the task title. Keys derive from row content and
occurrence, so a rerun skips rows that were already imported and a stopped run can resume.
"""
import json
from collections import Counter
from datetime import date, datetime, time
from typing import Literal
from uuid import uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from .google import fingerprint, now, record, unique
from .imports import HEADER, PRIORITY, STATUS, parse_day
from .models import HubError, Principal, Workspace
from .projects import CreateProject, write_project
from .records import RowChange, WorkspaceRows
from .tasks import checked_fields, choice, task_fields

TITLE_LIMIT = 120


class SheetTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: str | None
    title: str = Field(min_length=1, max_length=TITLE_LIMIT)
    description: str = Field(max_length=8000)
    status_key: Literal["todo", "in_progress", "done"]
    priority_key: Literal["low", "normal", "high"]
    due_date: date | None
    completion_day: date | None
    row: int


class RowError(BaseModel):
    row: int
    message: str


def title_of(todo: str, fallback: str) -> tuple[str, bool]:
    """First non-empty line of TODO, cut to the title limit. True when the full text must be kept elsewhere."""
    lines = [line.strip() for line in todo.splitlines() if line.strip()]
    first = lines[0] if lines else fallback.strip()
    cut = first[:TITLE_LIMIT - 1] + "…" if len(first) > TITLE_LIMIT else first
    return cut, len(lines) > 1 or len(first) > TITLE_LIMIT


def parse_rows(rows: list[list[str]]) -> tuple[dict[str, SheetTask], list[RowError]]:
    if not rows or [cell.strip() for cell in rows[0][:9]] != HEADER:
        raise HubError("invalid_input", 422, "タスク一覧の9列の見出しを確認してください")
    tasks: dict[str, SheetTask] = {}
    errors: list[RowError] = []
    seen: Counter[str] = Counter()
    for number, raw in enumerate(rows[1:], start=2):
        row = [str(cell) for cell in raw[:9]] + [""] * (9 - len(raw[:9]))
        if not any(cell.strip() for cell in row):
            continue
        project, day, due, todo, state, finished, priority, memo, phase = [cell.strip() for cell in row]
        try:
            title, keep_full = title_of(row[3], project)
            if not title:
                raise ValueError("TODOが空です")
            notes = []
            if keep_full:
                notes.append("TODO（全文）：" + todo)
            if day:
                notes.append("日付：" + day)
            if state == "保留":
                notes.append("元のステータス：保留")
            if memo:
                notes.append("備考・メモ：" + memo)
            if phase:
                notes.append("フェーズ：" + phase)
            if state not in STATUS:
                raise ValueError(f"ステータス「{state}」に対応する状態がありません")
            if priority not in PRIORITY:
                raise ValueError(f"優先度「{priority}」に対応する値がありません")
            description = "\n".join(notes)
            if len(description) > 8000:
                raise ValueError("説明が8000文字を超えます")
            task = SheetTask(project=project or None, title=title, description=description, row=number,
                             status_key=STATUS[state], priority_key=PRIORITY[priority],
                             due_date=parse_day(due) if due else None,
                             completion_day=parse_day(finished) if state == "完了" and finished else None)
        except ValueError as exc:
            errors.append(RowError(row=number, message=str(exc).splitlines()[0][:200]))
            continue
        digest = fingerprint(row)
        seen[digest] += 1
        tasks[f"sheet-v1-{digest}-{seen[digest]}"] = task
    return tasks, errors


def project_key(name: str) -> str:
    return "sheet-project-v1-" + fingerprint(name)


def ensure_projects(store: WorkspaceRows, workspace: Workspace, actor: Principal,
                    tasks: dict[str, SheetTask]) -> dict[str, str]:
    """Create one project per タスク value. Projects with open tasks are active, the rest completed."""
    open_names = {task.project for task in tasks.values() if task.project and task.status_key != "done"}
    ids = {}
    for name in sorted({task.project for task in tasks.values() if task.project}):
        if len(name) > 120:
            raise HubError("invalid_input", 422, "120文字を超えるプロジェクト名があります")
        data = CreateProject(name=name, status="active" if name in open_names else "completed")
        result = write_project(store, workspace, actor, data, project_key(name), None, None)
        ids[name] = str(result["result_refs"]["project_id"])  # type: ignore[index]
    return ids


def import_tasks(store: WorkspaceRows, workspace: Workspace, actor: Principal, items: dict[str, SheetTask],
                 projects: dict[str, str]) -> dict[str, int]:
    if not 1 <= len(items) <= 100:
        raise HubError("invalid_input", 422, "1回の取り込みは1〜100件にしてください")
    rows = store.read_rows(workspace, ["Tasks", "Settings", "Projects"])
    project_ids = {row["id"] for row in rows["Projects"] if not row.get("archived_at")}
    changes: list[RowChange] = []
    for key, task in items.items():
        identifier = uuid5(workspace.id, f"{actor.user.id}/tasks/{key}")
        existing = unique(rows["Tasks"], "id", str(identifier))
        if existing:
            checked_fields(existing)
            continue
        project_id = projects.get(task.project) if task.project else None
        if task.project and project_id not in project_ids:
            raise HubError("not_found", 404, "移行先のプロジェクトが見つかりません")
        status = choice(rows["Settings"], "statuses", task.status_key)
        priority = choice(rows["Settings"], "priorities", task.priority_key)
        if bool(status["completed"]) != (task.status_key == "done"):
            raise HubError("invalid_input", 422, "完了状態の設定を確認してください")
        fields = task_fields({
            "title": task.title, "description": task.description, "project_id": project_id, "parent_id": None,
            "status_key": status["key"], "priority_key": priority["key"],
            "due_date": task.due_date.isoformat() if task.due_date else None, "estimate_minutes": None,
            "completed_at": None, "archived_at": None, "recurring_id": None, "occurrence_date": None,
            "import_key": key,
        })
        if status["completed"]:
            fields["completed_at"] = (datetime.combine(task.completion_day, time(12), ZoneInfo(workspace.timezone))
                                      .isoformat() if task.completion_day else now())
        changes.append(("Tasks", record(fields, str(identifier)), None))
    if changes:
        digest = fingerprint([row["id"] for _, row, _ in changes])
        event = record({"operation_id": str(uuid5(workspace.id, "sheet-import/" + digest)),
                        "actor_id": str(actor.user.id), "source": actor.source, "entity_type": "workspace",
                        "entity_id": str(workspace.id), "action": "import", "request_hash": digest,
                        "result_refs": json.dumps({"created": len(changes)})})
        store.save_rows(workspace, changes, event)
    return {"created": len(changes), "skipped": len(items) - len(changes)}


def migrate(store: WorkspaceRows, workspace: Workspace, actor: Principal, rows: list[list[str]],
            dry_run: bool, batch: int = 50) -> dict[str, object]:
    tasks, errors = parse_rows(rows)
    names = Counter(task.project or "（未所属）" for task in tasks.values())
    summary: dict[str, object] = {
        "rows": len(tasks), "errors": [error.model_dump() for error in errors],
        "projects": dict(names.most_common()),
        "status": dict(Counter(task.status_key for task in tasks.values())),
        "titles_shortened": sum(task.description.startswith("TODO（全文）") for task in tasks.values()),
        "done_without_date": sum(task.status_key == "done" and task.completion_day is None for task in tasks.values()),
        "dry_run": dry_run,
    }
    if dry_run or errors:
        return summary
    projects = ensure_projects(store, workspace, actor, tasks)
    created = skipped = 0
    items = list(tasks.items())
    for start in range(0, len(items), batch):
        result = import_tasks(store, workspace, actor, dict(items[start:start + batch]), projects)
        created += result["created"]
        skipped += result["skipped"]
    summary |= {"created": created, "skipped": skipped, "project_ids": projects}
    return summary
