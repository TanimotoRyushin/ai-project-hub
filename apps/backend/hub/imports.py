import csv
from collections import Counter
from datetime import date, datetime, time
from typing import Literal, TextIO
from uuid import uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .custom_fields import change_values
from .google import fingerprint, now, record, unique
from .models import HubError, Principal, Text, Workspace
from .records import RowChange, WorkspaceRows
from .tasks import checked_fields, choice, task_fields


class ImportedTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Text
    description: str = Field(max_length=8000)
    status_key: Literal["todo", "in_progress", "done"]
    priority_key: Literal["low", "normal", "high"]
    due_date: date | None
    completion_day: date | None


def parse_day(value: str) -> date:
    return datetime.strptime(value.replace("-", "/"), "%Y/%m/%d").date()


HEADER = "タスク,日付,期限・締切日,TODO,ステータス,完了日,優先度,備考・メモ,フェーズ".split(",")
STATUS = {"": "todo", "未着手": "todo", "保留": "todo", "進行中": "in_progress",
          "対応中": "in_progress", "作業中": "in_progress", "完了": "done"}
PRIORITY = {"": "normal", "通常": "normal", "中": "normal", "高": "high", "低": "low"}


def parse_csv(stream: TextIO) -> dict[str, ImportedTask]:
    tasks: dict[str, ImportedTask] = {}
    seen: Counter[str] = Counter()
    try:
        reader = csv.reader(stream, strict=True)
        if next(reader, []) != HEADER:
            raise ValueError("タスク一覧の9列の見出しを確認してください。")
        for raw in reader:
            row = [v.strip() for v in raw]
            if not any(row):
                continue
            try:
                title, _, due, todo, state, finished, priority, _, _ = row
                description = "\n".join(f"{HEADER[i]}：{row[i]}" for i in (1, 3, 4, 5, 6, 7, 8) if row[i])
                task = ImportedTask(completion_day=parse_day(finished) if state == "完了" and finished else None,
                                    title=title or todo, description=description,
                                  due_date=parse_day(due) if due else None,
                                  status_key=STATUS[state], priority_key=PRIORITY[priority])
            except (KeyError, ValidationError, ValueError):
                raise ValueError(f"CSVの{reader.line_num}行目付近の列数・文字数・期限・完了日・状態・優先度を確認してください。") from None
            digest = fingerprint(row)
            seen[digest] += 1
            tasks[f"csv-v1-{digest}-{seen[digest]}"] = task
    except (UnicodeError, csv.Error):
        raise ValueError("UTF-8のCSV形式を確認してください。") from None
    return tasks



def import_batch(store: WorkspaceRows, workspace: Workspace, actor: Principal,
                 items: dict[str, ImportedTask]) -> dict[str, int]:
    import re

    if not 1 <= len(items) <= 50 or any(not re.fullmatch(r"csv-v1-[0-9a-f]{64}-[1-9][0-9]*", k) for k in items):
        raise HubError("invalid_input", 422, "取り込みキーまたは件数が不正です")
    rows = store.read_rows(workspace, ["Tasks", "Settings", "CustomFields"])
    changes: list[RowChange] = []
    for key, task in items.items():
        identifier = uuid5(workspace.id, f"{actor.user.id}/tasks/{key}")
        existing = unique(rows["Tasks"], "id", str(identifier))
        if existing:
            checked_fields(existing)
            if existing.get("import_key") not in (None, key):
                raise HubError("conflict", 409, "取り込みキーが一致しません")
            continue
        change_values(workspace, identifier, {}, {}, rows["CustomFields"], False)
        status = choice(rows["Settings"], "statuses", task.status_key)
        choice(rows["Settings"], "priorities", task.priority_key)
        if bool(status["completed"]) != (task.status_key == "done") or (task.completion_day and not status["completed"]):
            raise HubError("invalid_input", 422, "完了状態の設定を確認してください")
        fields = task_fields(task.model_dump(mode="json"))
        fields["import_key"] = key
        if status["completed"]:
            fields["completed_at"] = (datetime.combine(task.completion_day, time(12), ZoneInfo(workspace.timezone)).isoformat()
                                      if task.completion_day else now())
        changes.append(("Tasks", record(fields, str(identifier)), None))
    if changes:
        digest = fingerprint([row["id"] for _, row, _ in changes])
        event = record({"operation_id": str(uuid5(workspace.id, "import/" + digest)), "actor_id": str(actor.user.id),
                        "source": actor.source, "entity_type": "workspace", "entity_id": str(workspace.id),
                        "action": "import", "request_hash": digest, "result_refs": str(len(changes))})
        store.save_rows(workspace, changes, event)
    return {"created": len(changes), "skipped": len(items) - len(changes)}
