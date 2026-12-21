import json
import math
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, JsonValue, StrictBool, ValidationError, model_validator

from .google import fingerprint, now, record, unique
from .models import HubError, Principal, StorageUnavailable, Text, Workspace
from .records import Row, RowChange, WorkspaceRows

FieldType = Literal["Text", "Number", "Date", "Select", "MultiSelect", "Checkbox", "URL"]


class Option(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Text
    label: Text


Options = Annotated[list[Option], Field(max_length=100)]


class CreateField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text
    type: FieldType
    options: Options = Field(default_factory=list)
    required: StrictBool = False


class PatchField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text | None = None
    type: FieldType | None = None
    options: Options | None = None
    required: StrictBool | None = None
    archived_at: datetime | None = None

    @model_validator(mode="after")
    def validate_patch(self) -> "PatchField":
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set - {"archived_at"}):
            raise ValueError("更新項目を確認してください")
        if self.archived_at and self.archived_at.utcoffset() is None:
            raise ValueError("タイムゾーンを指定してください")
        return self


def field_view(workspace: Workspace, row: Row) -> dict[str, Any]:
    values = {k: row.get(k) for k in ("name", "type", "options", "required", "archived_at")}
    if fingerprint(values) != row.get("content_hash"):
        raise HubError("conflict", 409, "カスタム項目が直接編集されています")
    etag = fingerprint([str(workspace.id), "CustomFields", row["id"], row["version"], row["content_hash"]])
    return {**row, **values, "options": json.loads(str(values["options"])), "etag": f'"{etag}"'}


def validate_value(value: object, kind: str, keys: set[str]) -> None:
    valid = False
    if kind == "Text":
        valid = isinstance(value, str) and 0 < len(value) <= 8000
    elif kind == "Number":
        valid = type(value) is int or (type(value) is float and math.isfinite(value))
    elif kind == "Checkbox":
        valid = type(value) is bool
    elif kind == "Select":
        valid = isinstance(value, str) and value in keys
    elif kind == "MultiSelect":
        valid = isinstance(value, list) and all(isinstance(v, str) and v in keys for v in value) and len(value) == len(set(value))
    elif isinstance(value, str):
        try:
            if kind == "Date":
                valid = date.fromisoformat(value).isoformat() == value
            elif kind == "URL":
                url = HttpUrl(value)
                valid = url.username is None and url.password is None and value.lower().startswith(("http://", "https://"))
        except (ValidationError, ValueError):
            pass
    if not valid:
        raise HubError("invalid_input", 422, "カスタム値の型または選択肢を確認してください")


def value_index(rows: list[Row]) -> dict[str, dict[str, Row]]:
    result: dict[str, dict[str, Row]] = {}
    for row in rows:
        values = {key: row.get(key) for key in ("task_id", "field_id", "value", "archived_at")}
        if fingerprint(values) != row.get("content_hash"):
            raise HubError("conflict", 409, "カスタム値が直接編集されています")
        group = result.setdefault(str(row["task_id"]), {})
        key = str(row["field_id"])
        if key in group:
            raise StorageUnavailable()
        group[key] = row
    return result


def active_values(rows: dict[str, Row]) -> dict[str, Any]:
    return {key: json.loads(str(row["value"])) for key, row in rows.items() if not row.get("archived_at")}


def change_values(workspace: Workspace, task: UUID, stored: dict[str, Row], updates: dict[UUID, JsonValue],
                  definitions: list[Row], archived: bool) -> tuple[list[RowChange], dict[str, Any]]:
    active = active_values(stored)
    fields = {str(row["id"]): field_view(workspace, row) for row in definitions if not row.get("archived_at")}
    changes: list[RowChange] = []
    for field_id, value in updates.items():
        key = str(field_id)
        if key not in fields:
            raise HubError("not_found", 404, "カスタム項目が見つかりません")
        previous = stored.get(key)
        defn = fields[key]
        empty = value is None or (defn["type"] == "Text" and value == "") or (defn["type"] == "MultiSelect" and value == [])
        if empty:
            if key not in active:
                continue
            del active[key]
            assert previous is not None
            encoded = previous["value"]
        else:
            validate_value(value, defn["type"], {o["key"] for o in defn["options"]})
            active[key] = value
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        fields_row = {"task_id": str(task), "field_id": key, "value": encoded, "archived_at": now() if empty else None}
        identifier = str(previous["id"]) if previous else str(uuid5(task, f"field/{key}"))
        changes.append(("CustomValues", record(fields_row, identifier, previous), previous))
    if not archived and any(f["required"] and key not in active for key, f in fields.items()):
        raise HubError("invalid_input", 422, "必須のカスタム値を指定してください")
    return changes, active


def write_field(store: WorkspaceRows, workspace: Workspace, actor: Principal, data: CreateField | PatchField,
                key: str | None, field_id: UUID | None, match: str | None) -> dict[str, Any]:
    creating = isinstance(data, CreateField)
    rows = store.read_rows(workspace, ["CustomFields", "CustomValues", "Tasks"] + (["ActivityLogs"] if creating else []))
    incoming = data.model_dump(mode="json", exclude_unset=not creating)
    request_hash = fingerprint(incoming)
    previous = None
    if creating:
        operation = uuid5(workspace.id, f"{actor.user.id}/custom-fields/{key}")
        replay = unique(rows["ActivityLogs"], "operation_id", str(operation))
        if replay:
            if replay["request_hash"] != request_hash:
                raise HubError("conflict", 409, "再送時は元の入力を使用してください")
            return json.loads(str(replay["after"]))
        field_id = operation
        definition = {**incoming, "archived_at": None}
    else:
        assert field_id
        previous = unique(rows["CustomFields"], "id", str(field_id))
        if not previous:
            raise HubError("not_found", 404, "カスタム項目が見つかりません")
        old = field_view(workspace, previous)
        if not match:
            raise HubError("precondition_required", 428, "If-Match が必要です")
        if old["etag"] != match:
            raise HubError("conflict", 409, "カスタム項目が更新されています")
        operation = uuid5(field_id, match)
        definition = {k: old[k] for k in ("type", "options", "name", "required", "archived_at")} | incoming

    options = definition["options"]
    keys = {o["key"] for o in options}
    if len(keys) != len(options) or bool(options) != (definition["type"] in ("Select", "MultiSelect")):
        raise HubError("invalid_input", 422, "選択肢の設定を確認してください")
    assigned = set()
    for task_id, values in value_index(rows["CustomValues"]).items():
        entry = values.get(str(field_id))
        if entry and not entry.get("archived_at"):
            assigned.add(task_id)
            if previous and previous["type"] != definition["type"]:
                raise HubError("conflict", 409, "使用中の型の変更には移行が必要です")
            try:
                validate_value(json.loads(str(entry["value"])), definition["type"], keys)
            except HubError:
                raise HubError("conflict", 409, "使用中の値の移行が必要です") from None
    if definition["required"] and not definition["archived_at"] and any(
        not t.get("archived_at") and t["id"] not in assigned for t in rows["Tasks"]
    ):
        raise HubError("conflict", 409, "既存のタスクに値を設定してください")
    row = record({**definition, "options": json.dumps(options, ensure_ascii=False)}, str(field_id), previous)
    result = field_view(workspace, row)
    event = record({"operation_id": str(operation), "actor_id": str(actor.user.id), "source": actor.source,
                    "entity_type": "custom_field", "entity_id": str(field_id), "action": "create" if creating else "update",
                    "request_hash": request_hash, "after": json.dumps(result, ensure_ascii=False)})
    store.save_rows(workspace, [("CustomFields", row, previous)], event)
    return result
