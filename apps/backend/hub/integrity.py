"""Phase 7: detect direct Sheets edits and broken data, record SyncConflicts, resolve them."""
import json
from collections import Counter
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, JsonValue

from . import entities
from .entities import Spec
from .google import fingerprint, now, record
from .models import HubError, Principal, Workspace
from .records import Row, RowChange, WorkspaceRows
from .schema import WORKSPACE_TABS

CONFLICTS = Spec("SyncConflicts", "sync_conflict", "競合", ("baseline", "current", "resolution"))
Reason = Literal["duplicate_id", "invalid_value", "broken_reference", "stale_write", "ambiguous_write",
                 "structure_changed"]
Choice = Literal["accept_current", "restore_baseline", "dismiss"]
# Tabs a person may edit in Sheets; logs are append-only and checked only for duplicates.
CHECKED = tuple(tab for tab in WORKSPACE_TABS if tab not in ("ActivityLogs", "SyncConflicts"))
REFERENCES: dict[str, dict[str, str]] = {
    "Tasks": {"project_id": "Projects", "parent_id": "Tasks", "recurring_id": "RecurringTasks"},
    "TaskDependencies": {"prerequisite_id": "Tasks", "successor_id": "Tasks"},
    "TaskTags": {"task_id": "Tasks", "tag_id": "Tags"},
    "CustomValues": {"task_id": "Tasks", "field_id": "CustomFields"},
    "TimeEntries": {"task_id": "Tasks"},
    "Reports": {"project_id": "Projects"},
    "Assets": {"project_id": "Projects"},
    "Decisions": {"project_id": "Projects", "supersedes_id": "Decisions"},
    "Handoffs": {"project_id": "Projects"},
    "ExternalLinks": {"project_id": "Projects"},
}
DATES = {"Tasks": ("due_date", "occurrence_date"), "Projects": ("start_date", "target_end_date"),
         "TimeEntries": ("work_date",), "RecurringTasks": ("anchor_date", "end_date", "last_evaluated_date")}


class Resolve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    choice: Choice
    expected_current_hash: str
    patch: dict[str, JsonValue] | None = None


class Finding(BaseModel):
    entity_type: str
    entity_id: str | None
    reason: Reason
    message: str
    current: dict[str, Any] | None = None


def current_hash(row: Row | None) -> str:
    return fingerprint(row)


def valid_date(value: object) -> bool:
    try:
        date.fromisoformat(str(value))
        return True
    except ValueError:
        return False


def settings_keys(rows: list[Row], group: str) -> set[str] | None:
    entry = next((row for row in rows if row.get("key") == group), None)
    try:
        return {item["key"] for item in json.loads(str(entry["value"]))} if entry else None
    except (ValueError, TypeError, KeyError):
        return None


def scan(rows: dict[str, list[Row]]) -> list[Finding]:
    findings: list[Finding] = []
    ids = {tab: {str(row.get("id")) for row in rows[tab]} for tab in rows}
    statuses = settings_keys(rows["Settings"], "statuses")
    priorities = settings_keys(rows["Settings"], "priorities")
    for tab in CHECKED:
        counts = Counter(str(row.get("id")) for row in rows[tab])
        for row in rows[tab]:
            identifier = str(row.get("id") or "") or None
            def add(reason: Reason, message: str) -> None:
                findings.append(Finding(entity_type=tab, entity_id=identifier, reason=reason, message=message,
                                        current=dict(row)))
            if identifier is None:
                add("invalid_value", "IDが空です")
                continue
            if counts[identifier] > 1:
                add("duplicate_id", "同じIDの行が複数あります")
                continue
            if not entities.is_intact(tab, row):
                add("stale_write", "Hubの外で値が変更されています")
            for column, target in REFERENCES.get(tab, {}).items():
                value = row.get(column)
                if value and str(value) not in ids[target]:
                    add("broken_reference", f"{column} の参照先がありません")
            for column in DATES.get(tab, ()):
                value = row.get(column)
                if value not in (None, "") and not valid_date(value):
                    add("invalid_value", f"{column} の日付が不正です")
            if tab == "Tasks":
                if statuses is not None and row.get("status_key") not in statuses:
                    add("invalid_value", "状態キーが設定にありません")
                if priorities is not None and row.get("priority_key") not in priorities:
                    add("invalid_value", "優先度キーが設定にありません")
                estimate = row.get("estimate_minutes")
                if estimate not in (None, "") and (not isinstance(estimate, int | float) or estimate < 0
                                                   or int(estimate) != estimate):
                    add("invalid_value", "見積もりは0以上の整数にしてください")
    for tab in ("ActivityLogs",):
        counts = Counter(str(row.get("id")) for row in rows[tab])
        for identifier, count in counts.items():
            if count > 1:
                findings.append(Finding(entity_type=tab, entity_id=identifier, reason="duplicate_id",
                                        message="履歴のIDが重複しています"))
    return findings


def baseline(rows: list[Row], tab: str, entity_id: str | None) -> dict[str, Any] | None:
    """The last value the Hub wrote, taken from the activity log snapshot."""
    for event in reversed(rows):
        if event.get("entity_id") == entity_id and event.get("after"):
            try:
                after = json.loads(str(event["after"]))
            except ValueError:
                continue
            if isinstance(after, dict) and after.get("id") == entity_id:
                return {key: after.get(key) for key in entities.columns(tab) if key in after}
    return None


def conflict_id(workspace: Workspace, finding: Finding) -> str:
    return str(uuid5(workspace.id, f"conflict/{finding.entity_type}/{finding.entity_id}/{finding.reason}/"
                                   f"{current_hash(finding.current)}"))


def reconcile(store: WorkspaceRows, workspace: Workspace, actor: Principal | None, dry_run: bool,
              run_id: str) -> dict[str, Any]:
    rows = store.read_rows(workspace, list(WORKSPACE_TABS))
    findings = scan(rows)
    known = {str(row["id"]): row for row in rows["SyncConflicts"]}
    changes: list[RowChange] = []
    new = []
    operation = uuid5(workspace.id, f"reconcile/{run_id}")
    for finding in findings:
        identifier = conflict_id(workspace, finding)
        if identifier in known:
            continue
        new.append(identifier)
        if not dry_run:
            values = {"operation_id": str(operation), "entity_type": finding.entity_type,
                      "entity_id": finding.entity_id, "observed_at": now(), "reason": finding.reason,
                      "baseline": json.dumps(baseline(rows["ActivityLogs"], finding.entity_type, finding.entity_id),
                                             ensure_ascii=False),
                      "current": json.dumps(finding.current, ensure_ascii=False) if finding.current else None,
                      "status": "open", "resolution": None, "resolved_by": None, "resolved_at": None}
            changes.append(("SyncConflicts", record(values, identifier), None))
    summary = {"dry_run": dry_run, "checked_rows": sum(len(rows[tab]) for tab in CHECKED),
               "findings": [finding.model_dump(exclude={"current"}) | {"conflict_id": conflict_id(workspace, finding)}
                            for finding in findings],
               "new_conflicts": new,
               "counts": dict(Counter(finding.reason for finding in findings))}
    if changes:
        store.save_rows(workspace, changes, entities.event(operation, actor, "sync_conflict", str(operation),
                                                            "reconcile", fingerprint(run_id), after=summary))
    return summary


def conflict_view(workspace: Workspace, row: Row) -> dict[str, Any]:
    return entities.view(workspace, CONFLICTS, row)


def resolve(store: WorkspaceRows, workspace: Workspace, actor: Principal, identifier: UUID,
            data: Resolve) -> dict[str, Any]:
    names = list(WORKSPACE_TABS)
    rows = store.read_rows(workspace, names)
    conflict_row = entities.find(rows["SyncConflicts"], identifier)
    if conflict_row is None:
        raise HubError("not_found", 404, "競合が見つかりません")
    conflict = conflict_view(workspace, conflict_row)
    if conflict["status"] != "open":
        raise HubError("conflict", 409, "解消済みの競合です")
    tab = str(conflict["entity_type"])
    matches = [row for row in rows.get(tab, []) if str(row.get("id")) == conflict["entity_id"]]
    target = matches[0] if len(matches) == 1 else None
    if current_hash(target if target is not None else None) != data.expected_current_hash and data.choice != "dismiss":
        raise HubError("preview_stale", 409, "対象の行が変わりました。競合を再確認してください")
    changes: list[RowChange] = []
    if data.choice != "dismiss":
        if target is None or tab not in CHECKED:
            raise HubError("conflict", 409, "この競合は行を選んで修復できません。Sheetsで重複や削除を直してください")
        if data.choice == "accept_current":
            values = entities.stored_fields(tab, target)
        else:
            if not conflict.get("baseline"):
                raise HubError("conflict", 409, "復元できる前回の値がありません")
            values = entities.stored_fields(tab, target) | {
                key: value for key, value in conflict["baseline"].items() if key in entities.columns(tab)}
        if data.patch:
            unknown = set(data.patch) - set(entities.columns(tab))
            if unknown:
                raise HubError("invalid_input", 422, "変更できない項目が含まれています")
            values |= {key: (json.dumps(value, ensure_ascii=False) if isinstance(value, dict | list) else value)
                       for key, value in data.patch.items()}
        repaired = record(values, str(target["id"]), target)
        # The repaired row must pass the same checks, otherwise nothing is written.
        trial = {name: [repaired if row is target else row for row in rows[name]] for name in names}
        remaining = [f for f in scan(trial) if f.entity_type == tab and f.entity_id == str(target["id"])]
        if remaining:
            raise HubError("invalid_input", 422, "修復後の値にも問題があります: " + "、".join(f.message for f in remaining))
        changes.append((tab, repaired, target))
    values = entities.stored_fields("SyncConflicts", conflict_row) | {
        "status": "resolved", "resolved_by": str(actor.user.id), "resolved_at": now(),
        "resolution": json.dumps({"choice": data.choice, "patch": data.patch}, ensure_ascii=False)}
    resolved = record(values, str(identifier), conflict_row)
    changes.insert(0, ("SyncConflicts", resolved, conflict_row))
    store.save_rows(workspace, changes, entities.event(uuid5(identifier, data.expected_current_hash), actor,
                                                        "sync_conflict", str(identifier), "resolve",
                                                        fingerprint(data.model_dump(mode="json"))))
    return conflict_view(workspace, resolved)


def list_conflicts(workspace: Workspace, rows: list[Row], status: str | None,
                   entity_type: str | None) -> list[dict[str, Any]]:
    items = []
    for row in rows:
        if status and row.get("status") != status:
            continue
        if entity_type and row.get("entity_type") != entity_type:
            continue
        item = conflict_view(workspace, row)
        item["current_hash"] = None
        items.append(item)
    return items


def with_current_hash(item: dict[str, Any], rows: dict[str, list[Row]]) -> dict[str, Any]:
    tab = str(item["entity_type"])
    matches = [row for row in rows.get(tab, []) if str(row.get("id")) == item["entity_id"]]
    item["current_hash"] = current_hash(matches[0] if len(matches) == 1 else None)
    item["live"] = matches[0] if len(matches) == 1 else None
    return item


def parse_since(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise HubError("invalid_input", 422, "since にはタイムゾーンを指定してください")
    return parsed
