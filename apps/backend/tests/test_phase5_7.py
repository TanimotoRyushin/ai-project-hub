import json
import time
from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from hub.api import build_api
from hub.config import Config
from hub.google import FOLDER
from hub.demo import DEMO_USER, DemoStorage, MemoryRegistry
from hub.jobs import job_key, signature
from hub.recurring import occurrences
from hub.service import WorkspaceService
from test_mcp_tools import Mcp, ready_workspace
from test_phase1 import AUTH, KEY, setup  # noqa: F401  (pytest fixture)

_counter = [0]


def key(extra: dict[str, str] | None = None) -> dict[str, str]:
    _counter[0] += 1
    return AUTH | {"Idempotency-Key": f"k-{_counter[0]}"} | (extra or {})


@pytest.fixture
def ws(setup):  # noqa: F811
    client, service, storage = setup
    workspace = ready_workspace(client, storage)
    base = f"/api/v1/workspaces/{workspace}"
    project = client.post(base + "/projects", json={"name": "Hub", "summary": "概要"}, headers=key()).json()["data"]
    return client, storage, workspace, base, project["result_refs"]["project_id"]


def documents(storage: DemoStorage) -> list[str]:
    return [k for k, v in storage.drive().items() if v["mime_type"] != FOLDER]


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()["data"]


# Phase 5 -----------------------------------------------------------------------

def test_instructions_and_docs_projection(ws):
    client, storage, workspace, base, project_id = ws
    url = f"{base}/projects/{project_id}"
    first = ok(client.get(url + "/instructions", headers=AUTH))
    assert first["instructions"] == ""
    assert client.patch(url + "/instructions", json={"instructions": "x"}, headers=AUTH).status_code == 428
    saved = ok(client.patch(url + "/instructions", json={"instructions": "テストを実行する"},
                            headers=AUTH | {"If-Match": first["etag"]}))
    assert client.patch(url + "/instructions", json={"instructions": "stale"},
                        headers=AUTH | {"If-Match": first["etag"]}).status_code == 409
    projected = ok(client.post(url + "/projection", headers=AUTH))
    assert projected["projection_status"] == "ready"
    docs = {projected["overview_doc_id"], projected["instructions_doc_id"]}
    assert "テストを実行する" in storage.drive()[projected["instructions_doc_id"]]["text"]
    # Changing projected content marks the Docs stale; projecting again updates the same files.
    changed = ok(client.patch(url, json={"summary": "新しい概要"}, headers=AUTH | {"If-Match": projected["etag"]}))
    assert changed["projection_status"] == "pending"
    again = ok(client.post(url + "/projection", headers=AUTH))
    assert {again["overview_doc_id"], again["instructions_doc_id"]} == docs
    assert "新しい概要" in storage.drive()[again["overview_doc_id"]]["text"]
    assert len(documents(storage)) == 2
    assert saved["instructions"] == "テストを実行する"


def test_projection_reuses_marked_doc_after_lost_response(ws):
    client, storage, workspace, base, project_id = ws
    url = f"{base}/projects/{project_id}/projection"
    original = storage.save_rows

    def lose(workspace: Any, changes: Any, event: Any) -> None:
        if event["action"] == "projection":
            raise RuntimeError("lost")
        original(workspace, changes, event)

    storage.save_rows = lose
    with pytest.raises(RuntimeError):
        client.post(url, headers=AUTH)
    storage.save_rows = original
    assert len(documents(storage)) == 2
    ok(client.post(url, headers=AUTH))
    assert len(documents(storage)) == 2


def test_decisions_supersede_and_accept(ws):
    client, _, _, base, project_id = ws
    path = base + "/decisions"
    body = {"project_id": project_id, "title": "保管先", "background": "共通化", "decision": "Driveを使う",
            "rationale": "利用中"}
    first = ok(client.post(path, json=body, headers=key()), 201)
    assert first["status"] == "accepted" and first["alternatives"] == []
    replace = body | {"decision": "Sheetsを使う", "supersedes_id": first["id"], "superseded_etag": first["etag"]}
    headers = key()
    second = ok(client.post(path, json=replace, headers=headers), 201)
    assert ok(client.post(path, json=replace, headers=headers), 201) == second
    assert client.post(path, json=replace, headers=key()).status_code == 409  # old etag is stale now
    statuses = {item["id"]: item["status"] for item in client.get(path, params={"project_id": project_id},
                                                                   headers=AUTH).json()["data"]}
    assert statuses == {first["id"]: "superseded", second["id"]: "accepted"}
    proposal = ok(client.post(path, json=body | {"status": "proposed"}, headers=key()), 201)
    accepted = ok(client.patch(f"{path}/{proposal['id']}", json={"status": "accepted"},
                               headers=AUTH | {"If-Match": proposal["etag"]}))
    assert accepted["status"] == "accepted"
    assert client.patch(f"{path}/{proposal['id']}", json={"status": "rejected"},
                        headers=AUTH | {"If-Match": accepted["etag"]}).status_code == 409
    assert client.post(path, json=body | {"project_id": str(uuid4())}, headers=key()).status_code == 404
    accepted_only = client.get(path, params={"project_id": project_id, "status": "accepted"}, headers=AUTH)
    assert len(accepted_only.json()["data"]) == 2


def test_handoffs_links_and_activity(ws):
    client, _, _, base, project_id = ws
    task = ok(client.post(base + "/tasks", json={"title": "所属", "project_id": project_id}, headers=key()), 201)
    other = ok(client.post(base + "/tasks", json={"title": "所属外"}, headers=key()), 201)
    path = base + "/handoffs"
    body = {"project_id": project_id, "summary": "設計完了", "next_actions": ["実装"], "task_ids": [task["id"]],
            "source": "claude-code"}
    assert client.post(path, json=body | {"task_ids": [other["id"]]}, headers=key()).status_code == 404
    first = ok(client.post(path, json=body, headers=key()), 201)
    time.sleep(0.002)
    second = ok(client.post(path, json=body | {"summary": "実装中"}, headers=key()), 201)
    listed = client.get(path, params={"project_id": project_id}, headers=AUTH).json()["data"]
    assert [item["id"] for item in listed] == [second["id"], first["id"]]
    assert ok(client.get(f"{base}/tasks/{task['id']}", headers=AUTH))["status_key"] == "todo"

    links = base + "/external-links"
    bad = {"project_id": project_id, "title": "資料", "url": "https://user:pw@example.org/"}
    assert client.post(links, json=bad, headers=key()).status_code == 422
    assert client.post(links, json=bad | {"url": "javascript:alert(1)"}, headers=key()).status_code == 422
    link = ok(client.post(links, json=bad | {"url": "https://example.org/docs"}, headers=key()), 201)
    archived = ok(client.patch(f"{links}/{link['id']}", json={"archived_at": "2026-12-21T00:00:00Z"},
                               headers=AUTH | {"If-Match": link["etag"]}))
    assert archived["archived_at"]
    assert client.get(links, params={"project_id": project_id}, headers=AUTH).json()["data"] == []

    changes = client.get(base + "/activity-logs", params={"project_id": project_id, "entity_type": "handoff"},
                         headers=AUTH).json()["data"]
    assert len(changes) == 2 and changes[0]["after"]["summary"] == "設計完了"
    assert client.get(base + "/activity-logs", params={"since": "2026-01-01T00:00:00"}, headers=AUTH).status_code == 422
    future = client.get(base + "/activity-logs", params={"since": "2999-01-01T00:00:00Z"}, headers=AUTH)
    assert future.json()["data"] == []


def test_project_context_levels_and_limits(ws):
    client, storage, workspace, base, project_id = ws
    project = ok(client.get(f"{base}/projects/{project_id}", headers=AUTH))
    client.patch(f"{base}/projects/{project_id}/instructions", json={"instructions": "指" * 3000},
                 headers=AUTH | {"If-Match": project["etag"]})
    for n in range(4):
        client.post(base + "/tasks", json={"title": f"T{n}", "project_id": project_id}, headers=key())
    client.post(base + "/handoffs", json={"project_id": project_id, "summary": "前回まで"}, headers=key())
    url = f"{base}/projects/{project_id}/context"
    minimal = ok(client.get(url, params={"level": "minimal"}, headers=AUTH))
    assert minimal["progress"]["total"] == 4 and minimal["latest_handoff"]["summary"] == "前回まで"
    assert "instructions" not in minimal and minimal["notice"]
    standard = ok(client.get(url, params={"limit": 2, "max_chars": 1000}, headers=AUTH))
    assert len(standard["tasks"]) == 2 and standard["omitted"]["tasks"] == 2
    assert standard["truncated"] and len(standard["instructions"]) < 3000
    detailed = ok(client.get(url, params={"level": "detailed"}, headers=AUTH))
    assert detailed["changes"] and "external_links" in detailed
    assert client.get(url, params={"limit": 51}, headers=AUTH).status_code == 422


def test_assets_reference_managed_and_content(ws):
    client, storage, workspace, base, project_id = ws
    path = base + "/assets"
    file_id = storage.add_drive_file(workspace, "仕様書", "text/markdown", "あ" * 30)
    image = storage.add_drive_file(workspace, "図", "image/png", "")
    stranger = storage.add_drive_file(uuid4(), "他人", "text/plain", "secret")
    assert client.post(path, json={"project_id": project_id, "drive_file_id": stranger, "label": "x"},
                       headers=key()).status_code == 403
    ref = ok(client.post(path, json={"project_id": project_id, "drive_file_id": file_id, "label": "仕様書"},
                         headers=key()), 201)
    assert ref["source"] == "reference" and ref["availability"] == "available"
    assert client.post(path, json={"project_id": project_id, "drive_file_id": file_id, "label": "dup"},
                       headers=key()).status_code == 409
    part = ok(client.get(f"{path}/{ref['id']}/content", params={"offset": 10, "limit": 15}, headers=AUTH))
    assert part["text"] == "あ" * 15 and part["next_offset"] == 25 and part["trust"] == "untrusted_data"
    pic = ok(client.post(path, json={"project_id": project_id, "drive_file_id": image, "label": "図"},
                         headers=key()), 201)
    assert client.get(f"{path}/{pic['id']}/content", headers=AUTH).status_code == 415
    assert client.patch(f"{path}/{ref['id']}", json={"text": "x", "drive_revision": "1"},
                        headers=AUTH | {"If-Match": ref["etag"]}).status_code == 403

    headers = key()
    managed = ok(client.post(path, json={"project_id": project_id, "label": "設計", "text": "構成案"},
                             headers=headers), 201)
    assert ok(client.post(path, json={"project_id": project_id, "label": "設計", "text": "構成案"},
                          headers=headers), 201) == managed
    assert len(documents(storage)) == 4
    stale = client.patch(f"{path}/{managed['id']}", json={"text": "v2", "drive_revision": "0"},
                         headers=AUTH | {"If-Match": managed["etag"]})
    assert stale.status_code == 409
    updated = ok(client.patch(f"{path}/{managed['id']}", json={"text": "v2", "drive_revision": "1"},
                              headers=AUTH | {"If-Match": managed["etag"]}))
    assert updated["last_known_revision"] == "2"
    assert ok(client.get(f"{path}/{managed['id']}/content", headers=AUTH))["text"] == "v2"
    listed = client.get(path, params={"project_id": project_id, "q": "設"}, headers=AUTH).json()["data"]
    assert [item["id"] for item in listed] == [managed["id"]]


def test_mcp_resumes_from_shared_context(ws):
    client, _, workspace, _, project_id = ws
    tools = Mcp(client)
    tools.ok("save_handoff", workspace_id=workspace, idempotency_key="h-1",
             handoff={"project_id": project_id, "summary": "Claude Codeから", "next_actions": ["レビュー"],
                      "source": "claude-code"})
    tools.ok("save_decision", workspace_id=workspace, idempotency_key="d-1", decision={
        "project_id": project_id, "title": "方針", "background": "b", "decision": "d", "rationale": "r"})
    context = tools.ok("get_project_context", workspace_id=workspace, project_id=project_id)["data"]
    assert context["latest_handoff"]["next_actions"] == ["レビュー"] and context["decisions"][0]["title"] == "方針"
    latest = tools.ok("get_latest_handoff", workspace_id=workspace, project_id=project_id)["data"]
    assert latest["summary"] == "Claude Codeから"
    instructions = tools.ok("get_project_instructions", workspace_id=workspace, project_id=project_id)["data"]
    tools.ok("update_project_instructions", workspace_id=workspace, project_id=project_id, instructions="必ず試験",
             etag=instructions["etag"])
    created = tools.ok("create_asset", workspace_id=workspace, project_id=project_id, label="メモ", text="本文",
                       idempotency_key="a-1")["data"]
    assert tools.ok("read_asset", workspace_id=workspace, asset_id=created["id"])["data"]["text"] == "本文"
    changes = tools.ok("get_changes", workspace_id=workspace, since="2000-01-01T00:00:00Z", project_id=project_id)
    assert {item["entity_type"] for item in changes["data"]} >= {"handoff", "decision", "asset"}


# Phase 6 -----------------------------------------------------------------------

def days(rule: dict[str, Any], start: str, end: str) -> list[str]:
    return [d.isoformat() for d in occurrences(rule, date.fromisoformat(start), date.fromisoformat(end))]


def test_occurrence_rules_month_end_leap_and_weeks():
    monthly = {"unit": "month", "interval": 1, "anchor_date": "2027-01-31", "weekdays": [], "end_date": None}
    assert days(monthly, "2027-01-01", "2028-04-30")[:4] == ["2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30"]
    assert "2028-02-29" in days(monthly, "2028-02-01", "2028-03-01")
    weekly = {"unit": "week", "interval": 2, "anchor_date": "2026-12-07", "weekdays": [1, 3], "end_date": "2026-12-31"}
    assert days(weekly, "2026-12-01", "2027-01-31") == ["2026-12-07", "2026-12-09", "2026-12-21", "2026-12-23"]
    daily = {"unit": "day", "interval": 3, "anchor_date": "2026-12-30", "weekdays": [], "end_date": None}
    assert days(daily, "2026-12-01", "2027-01-05") == ["2026-12-30", "2027-01-02", "2027-01-05"]


def test_recurring_generation_is_idempotent(ws):
    client, storage, workspace, base, project_id = ws
    path = base + "/recurring-tasks"
    rule = {"name": "整理", "unit": "week", "weekdays": [1], "anchor_date": "2026-12-07",
            "template": {"title": "週次整理", "project_id": project_id, "due_offset_days": 2}}
    assert client.post(path, json=rule | {"unit": "day"}, headers=key()).status_code == 422
    saved = ok(client.post(path, json=rule, headers=key()), 201)
    headers = key()
    first = ok(client.post(path + "/generate", params={"target_date": "2026-12-21"}, headers=headers))
    assert len(first["created_task_ids"]) == 3
    assert ok(client.post(path + "/generate", params={"target_date": "2026-12-21"}, headers=headers)) == first
    again = ok(client.post(path + "/generate", params={"target_date": "2026-12-21"}, headers=key()))
    assert again["created_task_ids"] == []
    tasks = client.get(base + "/tasks", params={"project_id": project_id, "limit": 100}, headers=AUTH).json()["data"]
    generated = sorted((t["occurrence_date"], t["due_date"]) for t in tasks if t["recurring_id"] == saved["id"])
    assert generated == [("2026-12-07", "2026-12-09"), ("2026-12-14", "2026-12-16"), ("2026-12-21", "2026-12-23")]
    current = ok(client.get(f"{path}/{saved['id']}", headers=AUTH))
    assert current["last_evaluated_date"] == "2026-12-21"
    disabled = ok(client.patch(f"{path}/{saved['id']}", json={"enabled": False},
                               headers=AUTH | {"If-Match": current["etag"]}))
    assert ok(client.post(path + "/generate", params={"target_date": "2027-01-31"}, headers=key()))[
        "created_task_ids"] == []
    assert client.get(path, params={"enabled": False}, headers=AUTH).json()["data"] == [disabled]


def test_signed_job_endpoint(tmp_path):
    secret = tmp_path / "job-secret"
    secret.write_text("synthetic-job-secret")
    secret.chmod(0o600)
    registry, storage = MemoryRegistry(), DemoStorage()
    config = Config("demo", "unit-test", "http://localhost:3000", job_secret_path=secret)
    service = WorkspaceService(config.environment, registry, storage, frozenset({DEMO_USER.id}))
    app = build_api(config, service, lambda bearer: bearer, demo=storage)
    with TestClient(app, base_url="http://localhost:8000") as client:
        workspace = ready_workspace(client, storage)
        base = f"/api/v1/workspaces/{workspace}"
        client.post(base + "/recurring-tasks", headers=key(), json={
            "name": "日次", "unit": "day", "anchor_date": "2026-12-20", "template": {"title": "日次確認"}})
        body = json.dumps({"workspace_id": str(workspace), "run_id": "2026-12-21", "target_date": "2026-12-21"}).encode()
        stamp = str(int(time.time()))

        def post(kind: str, signed_kind: str, when: str = stamp, data: bytes = body) -> Any:
            mac = signature(job_key("synthetic-job-secret", "unit-test", workspace, signed_kind), when, body)
            return client.post(f"/api/v1/internal/jobs/{kind}", content=data,
                               headers={"X-Hub-Timestamp": when, "X-Hub-Signature": mac,
                                        "Content-Type": "application/json"})

        assert post("recurrence", "reconcile").status_code == 401
        assert post("recurrence", "recurrence", str(int(time.time()) - 600)).status_code == 401
        assert post("recurrence", "recurrence", data=body.replace(b"2026-12-21", b"2026-12-22")).status_code == 401
        first = post("recurrence", "recurrence").json()["data"]
        assert len(first["created_task_ids"]) == 2
        assert post("recurrence", "recurrence").json()["data"] == first
        assert post("reconcile", "reconcile").json()["data"]["findings"] == []


def test_time_summary_edit_and_report_filters(ws):
    client, _, _, base, project_id = ws
    task = ok(client.post(base + "/tasks", json={"title": "作業", "project_id": project_id, "estimate_minutes": 90},
                          headers=key()), 201)
    loose = ok(client.post(base + "/tasks", json={"title": "雑務"}, headers=key()), 201)
    for day, minutes, target in (("2026-12-28", 30, task), ("2026-12-31", 45, task), ("2027-01-01", 20, loose)):
        ok(client.post(base + "/time-entries", json={"task_id": target["id"], "work_date": day, "minutes": minutes},
                       headers=key()), 201)
    url = base + "/time-entries/summary"
    params = {"start_date": "2026-12-28", "end_date": "2027-01-04"}
    by_month = ok(client.get(url, params=params | {"group_by": "month"}, headers=AUTH))
    assert [(b["key"], b["actual_minutes"]) for b in by_month["buckets"]] == [("2026-12", 75), ("2027-01", 20)]
    by_week = ok(client.get(url, params=params | {"group_by": "week"}, headers=AUTH))
    assert by_week["buckets"] == [{"key": "2026-12-28", "actual_minutes": 95, "estimate_minutes": 0}]
    by_project = ok(client.get(url, params=params | {"group_by": "project"}, headers=AUTH))
    assert {(b["label"], b["actual_minutes"], b["estimate_minutes"]) for b in by_project["buckets"]} == {
        ("Hub", 75, 90), ("未分類", 20, 0)}
    assert client.get(url, params={"start_date": "2027-01-04", "end_date": "2027-01-04"}, headers=AUTH).status_code == 422
    entries = client.get(base + "/time-entries", params={"project_id": project_id}, headers=AUTH).json()["data"]
    assert len(entries) == 2
    edited = ok(client.patch(f"{base}/time-entries/{entries[0]['id']}", json={"minutes": 60},
                             headers=AUTH | {"If-Match": entries[0]["etag"]}))
    assert edited["minutes"] == 60
    assert client.patch(f"{base}/time-entries/{entries[0]['id']}", json={"minutes": 61},
                        headers=AUTH | {"If-Match": entries[0]["etag"]}).status_code == 409
    total = ok(client.get(url, params=params | {"group_by": "task"}, headers=AUTH))["total_minutes"]
    assert total == 125

    stats = ok(client.get(base + "/reports/context", params={"kind": "weekly", "start_date": "2026-12-28"},
                          headers=AUTH))
    report = ok(client.post(base + "/reports", json={"kind": "weekly", "start_date": "2026-12-28",
                                                     "counts_hash": stats["counts_hash"], "title": "週報",
                                                     "body": "本文"}, headers=key()), 201)
    assert ok(client.get(f"{base}/reports/{report['id']}", headers=AUTH))["context"]["actual_minutes"] == 125
    assert client.get(base + "/reports", params={"kind": "daily"}, headers=AUTH).json()["data"] == []
    assert len(client.get(base + "/reports", params={"start_date": "2026-12-28", "end_date": "2026-12-29"},
                          headers=AUTH).json()["data"]) == 1


# Phase 7 -----------------------------------------------------------------------

def test_reconcile_detects_and_repairs_direct_edits(ws):
    client, storage, workspace, base, project_id = ws
    task = ok(client.post(base + "/tasks", json={"title": "元のタイトル"}, headers=key()), 201)
    book = storage.books[workspace]
    row = next(r for r in book["Tasks"] if r["id"] == task["id"])
    row["title"] = "Sheetsで編集"
    assert client.get(f"{base}/tasks/{task['id']}", headers=AUTH).status_code == 409
    book["TaskTags"].append({"id": str(uuid4()), "created_at": "2026-12-21T00:00:00+00:00", "updated_at": "x",
                             "version": 1, "content_hash": "h", "task_id": task["id"], "tag_id": str(uuid4()),
                             "archived_at": None})

    preview = ok(client.post(base + "/reconcile", headers=key()))
    assert preview["dry_run"] and preview["counts"] == {"stale_write": 2, "broken_reference": 1}
    assert book["SyncConflicts"] == []
    saved = ok(client.post(base + "/reconcile", params={"dry_run": False}, headers=key()))
    assert len(saved["new_conflicts"]) == 3
    assert ok(client.post(base + "/reconcile", params={"dry_run": False}, headers=key()))["new_conflicts"] == []
    conflicts = client.get(base + "/sync-conflicts", params={"entity_type": "Tasks"}, headers=AUTH).json()["data"]
    assert len(conflicts) == 1
    detail = ok(client.get(f"{base}/sync-conflicts/{conflicts[0]['id']}", headers=AUTH))
    assert detail["baseline"]["title"] == "元のタイトル" and detail["live"]["title"] == "Sheetsで編集"
    url = f"{base}/sync-conflicts/{detail['id']}/resolve"
    assert client.post(url, json={"choice": "accept_current", "expected_current_hash": "old"},
                       headers=AUTH).status_code == 409
    resolved = ok(client.post(url, json={"choice": "restore_baseline",
                                         "expected_current_hash": detail["current_hash"]}, headers=AUTH))
    assert resolved["status"] == "resolved"
    # The orphan tag row cannot be repaired from the Hub: remove it in Sheets, then close its conflicts.
    orphan = book["TaskTags"].pop()
    for item in client.get(base + "/sync-conflicts", params={"entity_type": "TaskTags"}, headers=AUTH).json()["data"]:
        assert item["entity_id"] == orphan["id"]
        ok(client.post(f"{base}/sync-conflicts/{item['id']}/resolve",
                       json={"choice": "dismiss", "expected_current_hash": "any"}, headers=AUTH))
    assert client.get(base + "/sync-conflicts", headers=AUTH).json()["data"] == []
    assert ok(client.get(f"{base}/tasks/{task['id']}", headers=AUTH))["title"] == "元のタイトル"
    assert client.post(url, json={"choice": "dismiss", "expected_current_hash": "x"}, headers=AUTH).status_code == 409


def test_accept_current_validates_values(ws):
    client, storage, workspace, base, _ = ws
    task = ok(client.post(base + "/tasks", json={"title": "A"}, headers=key()), 201)
    row = next(r for r in storage.books[workspace]["Tasks"] if r["id"] == task["id"])
    row["status_key"] = "unknown"
    ok(client.post(base + "/reconcile", params={"dry_run": False}, headers=key()))
    conflicts = client.get(base + "/sync-conflicts", headers=AUTH).json()["data"]
    stale = next(c for c in conflicts if c["reason"] == "stale_write")
    detail = ok(client.get(f"{base}/sync-conflicts/{stale['id']}", headers=AUTH))
    url = f"{base}/sync-conflicts/{stale['id']}/resolve"
    bad = client.post(url, json={"choice": "accept_current", "expected_current_hash": detail["current_hash"]},
                      headers=AUTH)
    assert bad.status_code == 422
    fixed = client.post(url, json={"choice": "accept_current", "expected_current_hash": detail["current_hash"],
                                   "patch": {"status_key": "in_progress"}}, headers=AUTH)
    assert fixed.status_code == 200, fixed.text
    assert ok(client.get(f"{base}/tasks/{task['id']}", headers=AUTH))["status_key"] == "in_progress"


def test_repair_requires_admin_and_viewers_cannot_write(setup):  # noqa: F811
    from hub.models import Membership

    client, service, storage = setup
    workspace = ready_workspace(client, storage)
    base = f"/api/v1/workspaces/{workspace}"
    other = service.registry.users["other-user"]
    member = Membership(workspace_id=workspace, user_id=other.id, role="member")
    service.registry.members.append(member)
    headers = {"Authorization": "Bearer other-user"}
    assert client.get(base + "/sync-conflicts", headers=headers).status_code == 403
    assert client.post(base + "/reconcile", headers=headers | {"Idempotency-Key": "x"}).status_code == 403
    project = client.post(base + "/projects", json={"name": "P"}, headers=key()).json()["data"]
    body = {"project_id": project["result_refs"]["project_id"], "summary": "s"}
    assert client.post(base + "/handoffs", json=body, headers=headers | {"Idempotency-Key": "m"}).status_code == 201
    member.role = "viewer"
    assert client.post(base + "/handoffs", json=body, headers=headers | {"Idempotency-Key": "v"}).status_code == 403
    changes = client.get(base + "/activity-logs", headers=headers).json()["data"]
    assert changes and "after" not in changes[0]


# Local use ---------------------------------------------------------------------

def test_local_mcp_token_uses_installation_owner(tmp_path):
    token = tmp_path / "mcp-token"
    token.write_text("synthetic-local-token")
    token.chmod(0o600)
    registry, storage = MemoryRegistry(), DemoStorage()
    config = Config("google", "unit-test", "http://localhost:3000", local_mcp_token_file=token)
    service = WorkspaceService(config.environment, registry, storage, frozenset({DEMO_USER.id}))
    calls = []

    def owner():
        calls.append(1)
        return DEMO_USER

    app = build_api(config, service, lambda bearer: bearer, mcp_user=owner)
    with TestClient(app, base_url="http://127.0.0.1:8218") as client:
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_workspaces", "arguments": {}}}
        assert client.post("/mcp", headers=headers | {"Authorization": "Bearer wrong"}, json=call).status_code == 401
        result = client.post("/mcp", headers=headers | {"Authorization": "Bearer synthetic-local-token"}, json=call)
        assert result.status_code == 200 and not result.json()["result"].get("isError")
        assert calls == [1]
        evil = client.post("/mcp", headers=headers | {"Authorization": "Bearer synthetic-local-token",
                                                      "Host": "attacker.example"}, json=call)
        assert evil.status_code in (400, 421)


def test_scheduled_run_generates_once_per_day(setup):  # noqa: F811
    client, service, storage = setup
    workspace = ready_workspace(client, storage)
    base = f"/api/v1/workspaces/{workspace}"
    ready_workspace(client, storage, KEY | {"Idempotency-Key": "pending-ws"})  # second workspace, also ready
    client.post(base + "/recurring-tasks", headers=key(), json={
        "name": "日次", "unit": "day", "anchor_date": "2026-12-19", "template": {"title": "日次確認"}})
    day = lambda _: date(2026, 12, 21)  # noqa: E731
    first = service.scheduled_run(day)
    assert first[str(workspace)] == 3 and len(first) == 2
    assert service.scheduled_run(day) == first  # replay of the same day, nothing new
    titles = [t for t in client.get(base + "/tasks", params={"limit": 100}, headers=AUTH).json()["data"]
              if t["title"] == "日次確認"]
    assert len(titles) == 3


def test_local_mcp_command_keeps_token_private(tmp_path, monkeypatch, capsys):
    from scripts import local

    monkeypatch.setattr(local, "PRIVATE", tmp_path / "local")
    local.mcp_token(False)
    path = tmp_path / "local" / "mcp-token"
    secret = path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600 and len(secret) >= 40
    output = capsys.readouterr().out
    assert secret not in output and "$(cat " in output
    local.mcp_token(False)
    assert path.read_text() == secret
    local.mcp_token(True)
    assert path.read_text() != secret


def test_sheet_migration_maps_projects_and_resumes(setup):  # noqa: F811
    from hub.models import Principal

    client, service, storage = setup
    workspace = ready_workspace(client, storage)
    base = f"/api/v1/workspaces/{workspace}"
    actor = Principal(environment=service.environment, user=DEMO_USER, source="rest")
    header = ["タスク", "日付", "期限・締切日", "TODO", "ステータス", "完了日", "優先度", "備考・メモ", "フェーズ"]
    long_todo = "長い" * 70
    rows = [header,
            ["アプリ", "2026/05/28", "", "承認機能の追加\n", "完了", "2026/05/28"],
            ["アプリ", "2026/05/28", "", "承認機能の追加\n", "完了", "2026/05/28"],  # same row twice: two tasks
            ["LP", "2026/06/02", "2026/06/30", "1行目\n2行目", "進行中", "", "高", "メモ"],
            ["LP", "", "", long_todo, "保留", "", "", ""],
            ["", "", "", "", "", "", "", "", ""],
            ["1on1", "2026/05/28", "", "面談", "完了", "", "低"]]
    plan = service.migrate_sheet(actor, workspace, rows, True)
    assert plan["rows"] == 5 and plan["errors"] == [] and plan["titles_shortened"] == 2
    assert plan["projects"] == {"アプリ": 2, "LP": 2, "1on1": 1} and plan["done_without_date"] == 1
    assert storage.books[workspace]["Tasks"] == []

    original = storage.save_rows
    calls = []

    def flaky(*args):
        calls.append(1)
        if len(calls) == 5:  # 3 projects, first task batch, then fail on the second
            raise RuntimeError("lost")
        return original(*args)

    storage.save_rows = flaky
    with pytest.raises(RuntimeError):
        from hub import migration
        workspace_row = service.registry.workspace(workspace)
        migration.migrate(storage, workspace_row, actor, rows, False, batch=2)
    storage.save_rows = original
    done = service.migrate_sheet(actor, workspace, rows, False)
    assert done["created"] == 3 and done["skipped"] == 2
    again = service.migrate_sheet(actor, workspace, rows, False)
    assert again["created"] == 0 and again["skipped"] == 5

    projects = {p["name"]: p for p in client.get(base + "/projects", params={"limit": 100}, headers=AUTH).json()["data"]}
    assert set(projects) == {"アプリ", "LP", "1on1"}
    assert projects["LP"]["status"] == "active" and projects["アプリ"]["status"] == "completed"
    tasks = client.get(base + "/tasks", params={"project_id": projects["LP"]["id"]}, headers=AUTH).json()["data"]
    by_title = {t["title"]: t for t in tasks}
    first = by_title["1行目"]
    assert first["status_key"] == "in_progress" and first["priority_key"] == "high" and first["due_date"] == "2026-06-30"
    assert "TODO（全文）：1行目\n2行目" in first["description"] and "備考・メモ：メモ" in first["description"]
    held = next(t for t in tasks if t["title"].endswith("…"))
    assert len(held["title"]) == 120 and "元のステータス：保留" in held["description"] and held["status_key"] == "todo"
    app_tasks = client.get(base + "/tasks", params={"project_id": projects["アプリ"]["id"]}, headers=AUTH).json()["data"]
    assert len(app_tasks) == 2 and all(t["completed_at"].startswith("2026-05-28T12:00:00+09:00") for t in app_tasks)
    with pytest.raises(Exception):
        service.migrate_sheet(actor, workspace, [["違う見出し"]], True)


# Project folders -----------------------------------------------------------------

def test_project_folders_hold_docs_and_assets(ws):
    client, storage, workspace, base, _ = ws
    drive = storage.drive()
    created = ok(client.post(f"{base}/projects", json={"name": "フォルダ確認"}, headers=key()), 201)
    project_id = created["result_refs"]["project_id"]
    project = ok(client.get(f"{base}/projects/{project_id}", headers=AUTH))
    folder, assets_folder, documents_folder = (project[c] for c in ("folder_id", "assets_folder_id",
                                                                    "documents_folder_id"))
    root = drive[folder]["parent"]
    assert drive[root]["name"] == "projects" and drive[root]["parent"] is None
    assert drive[folder]["name"] == "フォルダ確認"
    assert drive[assets_folder]["parent"] == folder and drive[documents_folder]["parent"] == folder

    projected = ok(client.post(f"{base}/projects/{project_id}/projection", headers=AUTH))
    assert drive[projected["overview_doc_id"]]["parent"] == folder
    asset = ok(client.post(f"{base}/assets", json={"project_id": project_id, "label": "メモ", "text": "本文"},
                           headers=key()), 201)
    assert drive[asset["drive_file_id"]]["parent"] == assets_folder

    renamed = ok(client.patch(f"{base}/projects/{project_id}", json={"name": "改名後"},
                              headers=AUTH | {"If-Match": projected["etag"]}))
    assert renamed["folder_id"] == folder and drive[folder]["name"] == "改名後"
    # A second project shares the one "projects" folder.
    other = ok(client.post(f"{base}/projects", json={"name": "別件"}, headers=key()), 201)
    other_id = other["result_refs"]["project_id"]
    assert drive[ok(client.get(f"{base}/projects/{other_id}", headers=AUTH))["folder_id"]]["parent"] == root


def test_backfill_creates_missing_folders_and_moves_old_docs(setup):  # noqa: F811
    from hub import assets
    from hub.google import record
    from hub.projects import project_fields

    client, service, storage = setup
    workspace_id = ready_workspace(client, storage)
    base = f"/api/v1/workspaces/{workspace_id}"
    workspace = service.registry.workspace(UUID(str(workspace_id)))
    project_id = ok(client.post(f"{base}/projects", json={"name": "移行済み"}, headers=key()), 201)["result_refs"]["project_id"]
    drive = storage.drive()
    # Simulate a project from before folders existed: no folder IDs, and an old Doc outside any project folder.
    previous = next(r for r in storage.read_rows(workspace, ["Projects"])["Projects"] if r["id"] == project_id)
    values = project_fields(previous) | {"folder_id": None, "assets_folder_id": None, "documents_folder_id": None}
    storage.save_rows(workspace, [("Projects", record(values, project_id, previous), previous)], {"action": "test"})
    old = storage.create_file(workspace, "旧Doc", "application/vnd.google-apps.document", "x",
                              assets.markers(workspace, "project-overview", project_id)).id
    result = service.ensure_project_folders(workspace.id)
    assert result == {"projects": 1, "missing": 1, "created": 1}
    assert service.ensure_project_folders(workspace.id)["missing"] == 0
    count = len(drive)
    project = ok(client.get(f"{base}/projects/{project_id}", headers=AUTH))
    projected = ok(client.post(f"{base}/projects/{project_id}/projection", headers=AUTH))
    # Same folders were found again by marker, and the old Doc moved into the project folder.
    assert projected["overview_doc_id"] == old and drive[old]["parent"] == project["folder_id"]
    assert len(drive) == count + 1  # only the instructions Doc is new


def test_dashboard_open_tasks_carry_project_name(ws):
    client, _, _, base, project_id = ws
    ok(client.post(f"{base}/tasks", json={"title": "所属あり", "project_id": project_id}, headers=key()), 201)
    ok(client.post(f"{base}/tasks", json={"title": "未所属"}, headers=key()), 201)
    items = {t["title"]: t for t in ok(client.get(f"{base}/dashboard", headers=AUTH))["open_tasks"]}
    assert items["所属あり"]["project_id"] == project_id and items["所属あり"]["project_name"] == "Hub"
    assert items["未所属"]["project_id"] is None and items["未所属"]["project_name"] is None


def test_report_draft_groups_tasks_by_project(ws):
    from datetime import timedelta

    client, _, _, base, project_id = ws
    # Completed tasks are listed in completion order, then tasks in progress.
    for title, status, project in (("最初に完了", "done", project_id), ("実装", "in_progress", project_id),
                                   ("次に完了", "done", project_id), ("雑務", "done", None),
                                   ("未着手は出さない", "todo", project_id)):
        ok(client.post(f"{base}/tasks", json={"title": title, "status_key": status, "project_id": project},
                       headers=key()), 201)
        time.sleep(0.01)
    start = (date.today() - timedelta(days=3)).isoformat()
    data = ok(client.get(f"{base}/reports/context?kind=weekly&start_date={start}", headers=AUTH))
    assert [g["name"] for g in data["projects"]] == ["Hub", "プロジェクト未所属"]
    assert data["draft"] == ("Hub:\n - 最初に完了【完了】\n - 次に完了【完了】\n - 実装【進行中】\n\n"
                             "プロジェクト未所属:\n - 雑務【完了】\n")
