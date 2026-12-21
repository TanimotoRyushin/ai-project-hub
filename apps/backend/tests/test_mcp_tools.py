import json
from typing import Any
from uuid import UUID, uuid4

import pytest

from test_phase1 import AUTH, KEY, setup  # noqa: F401  (pytest fixture)

HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Authorization": "Bearer test-mcp",
    "MCP-Protocol-Version": "2025-11-25",
}


class Mcp:
    def __init__(self, client: Any) -> None:
        self.client = client
        self.counter = 0

    def call(self, name: str, **arguments: Any) -> dict[str, Any]:
        self.counter += 1
        response = self.client.post("/mcp", headers=HEADERS, json={
            "jsonrpc": "2.0", "id": self.counter, "method": "tools/call",
            "params": {"name": name, "arguments": json.loads(json.dumps(arguments, default=str))},
        })
        assert response.status_code == 200, response.text
        return response.json()["result"]

    def ok(self, name: str, **arguments: Any) -> Any:
        result = self.call(name, **arguments)
        assert not result.get("isError"), result
        return result["structuredContent"]

    def error(self, name: str, **arguments: Any) -> dict[str, Any]:
        result = self.call(name, **arguments)
        assert result.get("isError"), result
        return json.loads(result["content"][0]["text"])["error"]


def ready_workspace(client: Any, storage: Any, headers: dict[str, str] = KEY) -> UUID:
    """Create and initialize a workspace owned by the demo user."""
    op = client.post("/api/v1/workspaces", json={"name": "MCP tools"}, headers=headers).json()["data"]
    workspace = UUID(op["workspace_id"])
    storage.connected.add(workspace)
    resume = f"/api/v1/workspaces/{workspace}/operations/{op['id']}/resume"
    auth = {"Authorization": headers["Authorization"]}
    client.post(resume, headers=auth)
    assert client.post(resume, headers=auth).json()["data"]["state"] == "ready"
    return workspace


@pytest.fixture
def mcp(setup):  # noqa: F811
    client, _, storage = setup
    return Mcp(client), ready_workspace(client, storage), client, storage


def test_tools_list_covers_work_tools(mcp):
    tools, _, client, _ = mcp
    response = client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {item["name"] for item in response.json()["result"]["tools"]}
    assert {"list_projects", "create_task", "complete_task", "bulk_update_tasks", "add_dependency",
            "log_time", "save_report", "create_custom_field"} <= names


def test_project_and_task_workflow_matches_rest(mcp):
    tools, ws, client, _ = mcp
    context = tools.ok("get_workspace_context", workspace_id=ws)["data"]
    assert context["workspace"]["role"] == "owner"
    assert any(item["key"] == "done" for item in context["settings"]["statuses"])

    op = tools.ok("create_project", workspace_id=ws, project={"name": "MCP"}, idempotency_key="project-1")["data"]
    project_id = op["result_refs"]["project_id"]
    assert tools.ok("create_project", workspace_id=ws, project={"name": "MCP"}, idempotency_key="project-1")["data"] == op
    project = tools.ok("get_project", workspace_id=ws, project_id=project_id)["data"]
    renamed = tools.ok("update_project", workspace_id=ws, project_id=project_id,
                       patch={"name": "MCP 2"}, etag=project["etag"])["data"]
    assert renamed["name"] == "MCP 2"
    assert tools.error("update_project", workspace_id=ws, project_id=project_id,
                       patch={"name": "stale"}, etag=project["etag"])["code"] == "conflict"

    parent = tools.ok("create_task", workspace_id=ws, idempotency_key="task-parent",
                      task={"title": "Parent", "project_id": project_id})["data"]
    child = tools.ok("create_subtask", workspace_id=ws, parent_id=parent["id"], idempotency_key="task-child",
                     task={"title": "Child"})["data"]
    assert child["parent_id"] == parent["id"] and child["project_id"] == project_id

    rest = client.get(f"/api/v1/workspaces/{ws}/tasks/{child['id']}", headers=AUTH).json()["data"]
    assert rest == child
    listed = tools.ok("list_tasks", workspace_id=ws, project_id=project_id, limit=1)
    assert len(listed["data"]) == 1 and listed["next_cursor"]

    dependency = tools.ok("add_dependency", workspace_id=ws, prerequisite_id=child["id"],
                          successor_id=parent["id"], idempotency_key="dependency-1")["data"]
    assert tools.error("add_dependency", workspace_id=ws, prerequisite_id=parent["id"],
                       successor_id=child["id"], idempotency_key="dependency-2")["code"] == "conflict"
    assert tools.ok("list_tasks", workspace_id=ws, ready=True)["data"] == [
        tools.ok("get_task", workspace_id=ws, task_id=child["id"])["data"]]

    done = tools.ok("complete_task", workspace_id=ws, task_id=child["id"], etag=child["etag"],
                    idempotency_key="complete-1")["data"]
    assert done["completed_at"]
    assert tools.ok("complete_task", workspace_id=ws, task_id=child["id"], etag=child["etag"],
                    idempotency_key="complete-1")["data"] == done
    assert tools.ok("get_task", workspace_id=ws, task_id=parent["id"])["data"]["ready"]
    reopened = tools.ok("reopen_task", workspace_id=ws, task_id=child["id"], etag=done["etag"],
                        idempotency_key="reopen-1")["data"]
    assert reopened["completed_at"] in (None, "")
    removed = tools.ok("remove_dependency", workspace_id=ws, dependency_id=dependency["id"],
                       etag=dependency["etag"])["data"]
    assert removed["archived_at"]


def test_bulk_changes_require_preview_token(mcp):
    tools, ws, _, _ = mcp
    tasks = [tools.ok("create_task", workspace_id=ws, idempotency_key=f"bulk-task-{n}",
                      task={"title": f"Bulk {n}"})["data"] for n in range(2)]
    ids = [task["id"] for task in tasks]
    preview = tools.ok("bulk_update_tasks", workspace_id=ws, idempotency_key="bulk-preview",
                       task_ids=ids, change={"priority_key": "high"})["data"]
    assert all(tools.ok("get_task", workspace_id=ws, task_id=i)["data"]["priority_key"] == "normal" for i in ids)
    tools.ok("bulk_update_tasks", workspace_id=ws, idempotency_key="bulk-commit",
             preview_token=preview["preview_token"])
    assert all(tools.ok("get_task", workspace_id=ws, task_id=i)["data"]["priority_key"] == "high" for i in ids)
    assert tools.error("bulk_update_tasks", workspace_id=ws, idempotency_key="bulk-both", task_ids=ids,
                       change={"priority_key": "low"}, preview_token=preview["preview_token"])["code"] == "invalid_input"

    preview = tools.ok("archive_tasks", workspace_id=ws, idempotency_key="archive-preview", task_ids=ids)["data"]
    tools.ok("archive_tasks", workspace_id=ws, idempotency_key="archive-commit", preview_token=preview["preview_token"])
    assert {t["id"] for t in tools.ok("list_tasks", workspace_id=ws, archived=True)["data"]} == set(ids)
    preview = tools.ok("restore_tasks", workspace_id=ws, idempotency_key="restore-preview", task_ids=ids)["data"]
    tools.ok("restore_tasks", workspace_id=ws, idempotency_key="restore-commit", preview_token=preview["preview_token"])
    assert tools.ok("list_tasks", workspace_id=ws, archived=True)["data"] == []


def test_tags_fields_time_and_reports(mcp):
    tools, ws, _, _ = mcp
    tag = tools.ok("create_tag", workspace_id=ws, tag={"name": "検証"}, idempotency_key="tag-1")["data"]
    assert tools.ok("list_tags", workspace_id=ws, q="検")["data"] == [tag]
    field = tools.ok("create_custom_field", workspace_id=ws, field={"name": "Reviewed", "type": "Checkbox"},
                     idempotency_key="field-1")["data"]
    assert tools.ok("list_custom_fields", workspace_id=ws, type="Checkbox")["data"] == [field]
    task = tools.ok("create_task", workspace_id=ws, idempotency_key="tagged-task",
                    task={"title": "Tagged", "tag_ids": [tag["id"]], "custom_values": {field["id"]: True}})["data"]
    assert task["tag_ids"] == [tag["id"]] and task["custom_values"] == {field["id"]: True}

    entry = tools.ok("log_time", workspace_id=ws, idempotency_key="time-1",
                     entry={"task_id": task["id"], "work_date": "2026-12-21", "minutes": 30})["data"]
    assert tools.ok("list_time_entries", workspace_id=ws)["data"] == [entry | {"project_id": None}]
    context = tools.ok("get_report_context", workspace_id=ws, kind="daily", start_date="2026-12-21")["data"]
    report = tools.ok("save_report", workspace_id=ws, idempotency_key="report-1", report={
        "kind": "daily", "start_date": "2026-12-21", "counts_hash": context["counts_hash"],
        "title": "日報", "body": "MCPから保存"})["data"]
    edited = tools.ok("save_report", workspace_id=ws, idempotency_key="report-2", report_id=report["id"],
                      patch={"title": "日報", "body": "更新"}, etag=report["etag"])["data"]
    assert edited["body"] == "更新"
    listed = tools.ok("list_reports", workspace_id=ws)["data"]
    assert [item["id"] for item in listed] == [edited["id"]] and listed[0]["body"] == "更新"
    assert tools.error("save_report", workspace_id=ws, idempotency_key="report-3",
                       report_id=report["id"])["code"] == "invalid_input"


def test_mcp_cannot_reach_other_workspaces(setup):  # noqa: F811
    client, service, storage = setup
    tools = Mcp(client)
    other = ready_workspace(client, storage, KEY | {"Idempotency-Key": "other-ws"})
    owner = service.registry.users["other-user"]
    for member in service.registry.members:
        if member.workspace_id == other:
            member.user_id = owner.id
    for name, args in (("get_workspace_context", {}), ("list_tasks", {}), ("get_task", {"task_id": uuid4()}),
                       ("create_task", {"task": {"title": "x"}, "idempotency_key": "cross-1"})):
        error = tools.error(name, workspace_id=other, **args)
        assert error["code"] == "not_found" and error["request_id"]
