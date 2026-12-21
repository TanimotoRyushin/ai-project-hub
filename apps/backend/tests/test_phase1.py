from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from hub.api import build_api
from hub.config import Config
from hub.demo import DEMO_USER, DemoStorage, MemoryRegistry
from hub.google import Book, row_cells
from hub.models import CreateWorkspace, HubError, Principal, Resource, StorageUnavailable, User, Workspace
from hub.oauth import OAuthStorage
from hub.service import WorkspaceService

AUTH = {"Authorization": "Bearer demo-owner"}
KEY = AUTH | {"Idempotency-Key": "synthetic-request"}


class InterruptedStorage(DemoStorage):
    def __init__(self) -> None:
        super().__init__()
        self.attempts: list[Resource] = []

    def create(self, kind: Resource, workspace: Workspace, operation: UUID) -> str:
        self.attempts.append(kind)
        identifier = super().create(kind, workspace, operation)
        if kind == "drive_folder_id":
            raise StorageUnavailable()
        return identifier


@pytest.fixture
def setup():
    registry = MemoryRegistry()
    registry.users["other-user"] = User(id=uuid4(), display_name="Other")
    storage = InterruptedStorage()
    config = Config("demo", "unit-test", "http://localhost:3000", demo_mcp_token="test-mcp")
    service = WorkspaceService(config.environment, registry, storage, frozenset({DEMO_USER.id}))
    app = build_api(config, service, lambda bearer: bearer, demo=storage)
    with TestClient(app, base_url="http://localhost:8000") as client:
        yield client, service, storage


def test_rest_authorization_and_interrupted_creation(setup):
    client, _, storage = setup
    assert client.get("/api/v1/workspaces").status_code == 401
    assert client.post("/api/v1/workspaces", headers=AUTH, json={"name": "Test"}).status_code == 428
    response = client.post("/api/v1/workspaces", headers=KEY, json={"name": "=literal", "timezone": "Asia/Tokyo"})
    assert response.status_code == 202
    operation = response.json()["data"]
    workspace = operation["workspace_id"]
    other = {"Authorization": "Bearer other-user"}
    where = f"/api/v1/workspaces/{workspace}"
    operation_url = f"{where}/operations/{operation['id']}"
    assert client.get(where, headers=other).status_code == 404
    assert client.post(f"{where}/storage/oauth/start", headers=other).status_code == 404
    assert client.post(f"{operation_url}/resume", headers=other).status_code == 404
    assert client.post("/api/v1/workspaces", headers=KEY, json={"name": "Different"}).status_code == 409
    assert client.post("/api/v1/workspaces", headers=KEY, json={"name": "=literal"}).json()["data"] == operation
    assert client.post(f"{operation_url}/resume", headers=AUTH).json()["data"]["state"] == "pending"
    assert client.post(f"{where}/storage/oauth/start", headers=AUTH).json()["data"]["connected"]
    first = client.post(f"{operation_url}/resume", headers=AUTH).json()["data"]
    assert first["state"] == "needs_repair"
    assert client.get(f"{where}/initialization", headers=AUTH).json()["data"] == first
    second = client.post(f"{operation_url}/resume", headers=AUTH).json()["data"]
    assert second["state"] == "ready"
    assert storage.attempts == ["drive_folder_id", "management_sheet_id"]
    assert client.post(f"{operation_url}/resume", headers=AUTH).json()["data"] == second
    assert client.get(where, headers=AUTH).json()["data"]["name"] == "=literal"
    assert client.get(where, headers=AUTH).headers["cache-control"] == "no-store"


def test_workspaces_are_bound_to_environment_and_scope(setup):
    _, service, _ = setup
    actor = Principal(environment="other", user=DEMO_USER, source="rest")
    with pytest.raises(HubError, match="認証"):
        service.list(actor)
    actor = Principal(
        environment=service.environment, user=DEMO_USER, source="mcp", scopes=frozenset({"hub.read"}),
    )
    with pytest.raises(HubError, match="操作権限"):
        service.create(actor, CreateWorkspace(name="Test"), "key")


def test_mcp_and_rest_share_workspace_service(setup):
    client, _, _ = setup
    headers = {"Accept": "application/json, text/event-stream"}
    request = {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
    }
    assert client.post("/mcp", headers=headers, json=request).status_code == 401
    headers["Authorization"] = "Bearer test-mcp"
    response = client.post("/mcp", headers=headers, json=request)
    assert response.status_code == 200
    version = response.json()["result"]["protocolVersion"]
    headers["MCP-Protocol-Version"] = version
    result = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert "list_workspaces" in {item["name"] for item in result.json()["result"]["tools"]}
    result = client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "create_workspace", "arguments": {
            "workspace": {"name": "Synthetic MCP"}, "idempotency_key": "mcp-create",
        }},
    })
    assert not result.json()["result"].get("isError")
    assert client.get("/api/v1/workspaces", headers=AUTH).json()["data"][0]["name"] == "Synthetic MCP"
    assert client.get("/api/v1/workspaces", headers=headers).status_code == 401


def test_persisted_oauth_state_is_bound_and_consumed_once(tmp_path):
    store = OAuthStorage(tmp_path / "secrets", "test", "synthetic-client", "synthetic-secret", "http://localhost/callback", None)
    workspace = uuid4()
    url, browser = store.start("synthetic-user", workspace)
    from urllib.parse import parse_qs, urlsplit

    query = parse_qs(urlsplit(url).query)
    state = query["state"][0]
    assert query["code_challenge_method"] == ["S256"]
    with pytest.raises(HubError):
        store.consume(state, "wrong-cookie")
    reopened = OAuthStorage(tmp_path / "secrets", "test", "synthetic-client", "synthetic-secret", "http://localhost/callback", None)
    uid, returned, verifier = reopened.consume(state, browser)
    assert (uid, returned) == ("synthetic-user", workspace)
    assert verifier != query["code_challenge"][0]
    with pytest.raises(HubError):
        store.consume(state, browser)


def test_google_sheet_writes_are_typed():
    assert row_cells(["=literal", True, 4, None]) == {"values": [
        {"userEnteredValue": {"stringValue": "=literal"}},
        {"userEnteredValue": {"boolValue": True}},
        {"userEnteredValue": {"numberValue": 4}},
        {},
    ]}
    with pytest.raises(StorageUnavailable):
        Book._parse_row({"values": [{"userEnteredValue": {"formulaValue": "=1+1"}}]})


def test_ambiguous_absence_requires_reconciliation(setup):
    _, service, storage = setup
    actor = Principal(environment=service.environment, user=DEMO_USER, source="rest")
    operation = service.create(actor, CreateWorkspace(name="Test workspace"), "no-file")
    storage.connected.add(operation.workspace_id)
    first = service.resume(actor, operation.workspace_id, operation.id)
    assert first.state == "needs_repair"
    storage.resources.clear()
    again = service.resume(actor, operation.workspace_id, operation.id)
    assert again.state == "needs_repair"
    assert storage.attempts == ["drive_folder_id"]


def test_google_sheet_initialization_groups_header_protection_and_defaults():
    from unittest.mock import Mock

    from hub.google import GoogleAPI
    from hub.schema import WORKSPACE_TABS

    api = Mock(spec=GoogleAPI)
    api.request.side_effect = [
        {"sheets": [{"properties": {"sheetId": 0, "title": "Sheet1"}}]},
        {},
    ]
    book = Book(api, "synthetic-book", WORKSPACE_TABS)
    book.initialize({"Settings": [{"key": "statuses", "value": "[]"}]})
    batch = api.request.call_args.kwargs["json"]["requests"]
    assert len([step for step in batch if "addSheet" in step]) == len(WORKSPACE_TABS)
    protected = [step["addProtectedRange"]["protectedRange"] for step in batch if "addProtectedRange" in step]
    assert len(protected) == len(WORKSPACE_TABS)
    assert all(item["warningOnly"] is False for item in protected)
    assert len([step for step in batch if "appendCells" in step]) == 1


def test_parallel_creation_is_idempotent(setup):
    from concurrent.futures import ThreadPoolExecutor

    _, service, _ = setup
    actor = Principal(environment=service.environment, user=DEMO_USER, source="rest")
    data = CreateWorkspace(name="Concurrent synthetic workspace")
    with ThreadPoolExecutor(max_workers=4) as pool:
        operations = list(pool.map(lambda _: service.create(actor, data, "parallel-key"), range(4)))
    assert len({operation.id for operation in operations}) == 1
    assert len(service.list(actor)) == 1


def test_modern_mcp_discovery_and_tools(setup):
    client, _, _ = setup
    version = "2026-07-28"
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": "Bearer test-mcp",
        "Mcp-Protocol-Version": version,
    }
    params = {"_meta": {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }}
    response = client.post("/mcp", headers=headers | {"Mcp-Method": "server/discover"}, json={
        "jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": params,
    })
    assert response.status_code == 200
    assert "capabilities" in response.json()["result"]
    response = client.post("/mcp", headers=headers | {"Mcp-Method": "tools/list"}, json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": params,
    })
    assert response.status_code == 200
    assert "list_workspaces" in {item["name"] for item in response.json()["result"]["tools"]}


def test_sheets_registry_rejects_manual_edit_without_version_change():
    from unittest.mock import Mock

    from hub.google import SheetsRegistry, record

    workspace = Workspace(id=uuid4(), name="Original")
    row = record(SheetsRegistry.fields(workspace), str(workspace.id))
    row["version"] = 1.0
    book = Mock(spec=Book)
    book.rows.return_value = [row]
    registry = SheetsRegistry(book)
    loaded = registry.workspace(workspace.id)
    assert loaded is not None and loaded.name == "Original"
    row["name"] = "Manual edit"
    with pytest.raises(StorageUnavailable):
        registry.workspace(workspace.id)


def test_sheets_checkpoint_rejects_stale_revision_before_writing():
    from unittest.mock import Mock

    from hub.google import SheetsRegistry, record
    from hub.models import Operation

    workspace = Workspace(id=uuid4(), name="Original")
    original = record(SheetsRegistry.fields(workspace), str(workspace.id))
    later = record(SheetsRegistry.fields(workspace), str(workspace.id), original)
    book = Mock(spec=Book)
    book.tabs.return_value = {"Workspaces": 11, "SystemLogs": 12}
    book.rows.side_effect = [[original], [later]]
    registry = SheetsRegistry(book)
    loaded = registry.workspace(workspace.id)
    assert loaded is not None
    operation = Operation(id=uuid4(), workspace_id=workspace.id, actor_id=DEMO_USER.id, request_hash="test")
    with pytest.raises(StorageUnavailable):
        registry.checkpoint(loaded, operation)
    book.batch.assert_not_called()


def test_google_oauth_web_json_checks_redirect_and_permissions(tmp_path):
    import json

    path = tmp_path / "google-oauth-web.json"
    config = Config("google", "test", "http://localhost:3000", oauth_client_config_path=path)
    credentials = {"web": {
        "client_id": "synthetic-client",
        "client_secret": "synthetic-secret",
        "redirect_uris": ["http://localhost:3000/api/v1/auth/storage/callback"],
    }}
    path.write_text(json.dumps(credentials))
    path.chmod(0o644)
    with pytest.raises(ValueError, match="0600"):
        config.oauth_client_settings()
    path.chmod(0o600)
    assert config.oauth_client_settings() == ("synthetic-client", "synthetic-secret")
    credentials["web"]["redirect_uris"] = ["http://localhost:8000/api/v1/auth/storage/callback"]
    path.write_text(json.dumps(credentials))
    with pytest.raises(ValueError, match="redirect URI"):
        config.oauth_client_settings()


def test_tag_lifecycle(setup):
    client, service, storage = setup
    operation = client.post("/api/v1/workspaces", json={"name": "Test"}, headers=KEY).json()["data"]
    ws = operation["workspace_id"]
    path = f"/api/v1/workspaces/{ws}/tags"
    assert client.get(path, headers=AUTH).status_code == 409
    storage.connected.add(UUID(ws))
    base = f"/api/v1/workspaces/{ws}/operations/{operation['id']}/resume"
    client.post(base, headers=AUTH)
    assert client.post(base, headers=AUTH).json()["data"]["state"] == "ready"
    data = {"name": "  Review "}
    first = client.post(path, json=data, headers=KEY).json()["data"]
    assert first["name"] == "Review"
    assert client.get(path, headers={"Authorization": "Bearer other-user"}).status_code == 404
    assert client.post(path, headers=KEY, json={"name": "Other"}).status_code == 409
    key2 = KEY | {"Idempotency-Key": "second"}
    assert client.post(path, json={"name": "review"}, headers=key2).status_code == 409
    second = client.post(path, json={"name": "Done"}, headers=key2).json()["data"]
    page = client.get(path, headers=AUTH, params={"limit": 1}).json()
    assert page["data"] == [first]
    params = {"cursor": page["next_cursor"]}
    assert client.get(path, headers=AUTH, params=params).json()["data"] == [second]
    assert client.get(path, headers=AUTH, params=params | {"q": "other"}).status_code == 400
    url = f"{path}/{first['id']}"
    assert client.get(url, headers=AUTH).json()["data"] == first
    archive = {"archived_at": "2026-01-01T00:00:00Z"}
    assert client.patch(url, headers=AUTH, json=archive).status_code == 428
    headers = AUTH | {"If-Match": first["etag"]}
    archived = client.patch(url, headers=headers, json=archive).json()["data"]
    assert client.patch(url, headers=headers, json=archive).status_code == 409
    assert client.get(path, headers=AUTH, params={"archived": True}).json()["data"] == [archived]
    restored = client.patch(url, headers=AUTH | {"If-Match": archived["etag"]},
                            json={"archived_at": None}).json()["data"]
    assert client.get(path, headers=AUTH, params={"q": "REVIEW"}).json()["data"] == [restored]
    assert client.post(path, json=data, headers=KEY).json()["data"] == first
    service.registry.members[0].role = "viewer"
    assert client.post(path, json=data, headers=key2).status_code == 403


def test_project_task_workflow(setup):
    client, _, storage = setup
    op = client.post("/api/v1/workspaces", json={"name": "Task test"}, headers=KEY).json()["data"]
    ws = op["workspace_id"]
    storage.connected.add(UUID(ws))
    base = f"/api/v1/workspaces/{ws}"
    resume = f"{base}/operations/{op['id']}/resume"
    client.post(resume, headers=AUTH)
    assert client.post(resume, headers=AUTH).json()["data"]["state"] == "ready"
    projects, tasks = f"{base}/projects", f"{base}/tasks"
    project = {"name": "Phase 2", "goals": ["release"]}
    ref = client.post(projects, json=project, headers=KEY).json()["data"]
    assert client.post(projects, json=project, headers=KEY).json()["data"] == ref
    project_id = ref["result_refs"]["project_id"]
    url = f"{projects}/{project_id}"
    first = client.get(url, headers=AUTH).json()["data"]
    for column in ("summary", "background", "purpose", "instructions"):
        storage.books[UUID(ws)]["Projects"][0][column] = None
    assert client.get(url, headers=AUTH).json()["data"] == first
    assert first["goals"] == ["release"]
    assert client.get(projects, params={"q": "phase"}, headers=AUTH).json()["data"] == [first]
    assert client.patch(url, json={"status": "paused"}, headers=AUTH | {"If-Match": first["etag"]}).status_code == 200
    assert client.patch(url, json={"status": "active"}, headers=AUTH | {"If-Match": first["etag"]}).status_code == 409
    assert client.post(tasks, json={"title": "missing", "project_id": str(uuid4())}, headers=KEY).status_code == 404
    data = {"title": "Parent", "project_id": project_id}
    parent = client.post(tasks, json=data, headers=KEY).json()["data"]
    storage.books[UUID(ws)]["Tasks"][0]["description"] = None
    assert client.get(f"{tasks}/{parent['id']}", headers=AUTH).json()["data"] == parent
    assert parent["status_key"] == "todo" and parent["priority_key"] == "normal"
    assert client.post(tasks, json=data, headers=KEY).json()["data"] == parent
    key2 = KEY | {"Idempotency-Key": "child"}
    child = client.post(tasks, json=data | {"parent_id": parent["id"], "title": "Child"}, headers=key2).json()["data"]
    parent_url = f"{tasks}/{parent['id']}"
    assert client.patch(parent_url, json={"parent_id": child["id"]}, headers=AUTH | {"If-Match": parent["etag"]}).status_code == 409
    url = f"{tasks}/{child['id']}"
    done = client.patch(url, json={"status_key": "done"}, headers=AUTH | {"If-Match": child["etag"]}).json()["data"]
    assert done["completed_at"] and not done["ready"]
    assert client.get(parent_url, headers=AUTH).json()["data"]["child_progress"] == {"total": 1, "completed": 1}
    assert client.get(tasks, params={"status_key": "done", "q": "child"}, headers=AUTH).json()["data"] == [done]
    assert client.get(url, headers={"Authorization": "Bearer other-user"}).status_code == 404
    archived = client.patch(url, json={"archived_at": "2026-12-04T12:00:00Z"},
                            headers=AUTH | {"If-Match": done["etag"]}).json()["data"]
    assert client.get(tasks, params={"archived": True}, headers=AUTH).json()["data"] == [archived]
    restored = client.patch(url, json={"archived_at": None}, headers=AUTH | {"If-Match": archived["etag"]})
    assert restored.json()["data"]["archived_at"] is None


def test_dependency_graph_and_readiness(setup):
    client, _, storage = setup
    op = client.post("/api/v1/workspaces", json={"name": "Dependencies"}, headers=KEY).json()["data"]
    workspace = op["workspace_id"]
    base = f"/api/v1/workspaces/{workspace}"
    storage.connected.add(UUID(workspace))
    resume = f"{base}/operations/{op['id']}/resume"
    client.post(resume, headers=AUTH)
    assert client.post(resume, headers=AUTH).json()["data"]["state"] == "ready"
    tasks = f"{base}/tasks"
    edges = f"{base}/task-dependencies"
    a, b, c = [client.post(tasks, headers=AUTH | {"Idempotency-Key": name},
                           json={"title": name}).json()["data"] for name in ("A", "B", "C")]

    def link(first, second, key):
        return client.post(edges, headers=AUTH | {"Idempotency-Key": key},
                           json={"prerequisite_id": first["id"], "successor_id": second["id"]})

    ab = link(a, b, "ab").json()["data"]
    assert link(a, b, "ab").json()["data"] == ab
    assert link(a, b, "duplicate").status_code == 409
    assert link(b, c, "bc").status_code == 201
    assert link(c, a, "cycle").status_code == 409
    assert link(a, a, "self").status_code == 409
    assert link(a, {"id": str(uuid4())}, "missing").status_code == 404
    other = {"Authorization": "Bearer other-user"}
    assert client.get(edges, headers=other).status_code == 404
    assert client.get(edges, headers=AUTH, params={"task_id": b["id"], "direction": "incoming"}).json()["data"] == [ab]
    assert not client.get(f"{tasks}/{b['id']}", headers=AUTH).json()["data"]["ready"]
    done = client.post(f"{tasks}/{a['id']}/complete", headers=KEY | {"If-Match": a["etag"]})
    assert done.status_code == 200
    assert client.get(f"{tasks}/{b['id']}", headers=AUTH).json()["data"]["ready"]
    url = f"{edges}/{ab['id']}"
    assert client.delete(url, headers=AUTH).status_code == 428
    assert client.delete(url, headers=AUTH | {"If-Match": "stale"}).status_code == 409
    assert client.delete(url, headers=AUTH | {"If-Match": ab["etag"]}).json()["data"]["archived_at"]
    restored = link(a, b, "restore").json()["data"]
    assert restored["id"] == ab["id"] and restored["version"] == 3


def test_task_tag_assignment_and_atomic_retry(setup, monkeypatch):
    client, _, storage = setup

    def ready_workspace(key):
        op = client.post("/api/v1/workspaces", headers=AUTH | {"Idempotency-Key": key},
                         json={"name": key}).json()["data"]
        ws = UUID(op["workspace_id"])
        storage.connected.add(ws)
        path = f"/api/v1/workspaces/{ws}"
        resume = f"{path}/operations/{op['id']}/resume"
        client.post(resume, headers=AUTH)
        assert client.post(resume, headers=AUTH).json()["data"]["state"] == "ready"
        return path, storage.books[ws]

    base, book = ready_workspace("tag-workspace")
    other, _ = ready_workspace("other-workspace")

    def tag(path, name):
        return client.post(f"{path}/tags", headers=AUTH | {"Idempotency-Key": name},
                           json={"name": name}).json()["data"]["id"]

    a, b = tag(base, "A"), tag(base, "B")
    foreign = tag(other, "C")
    url = f"{base}/tasks"
    data = {"title": "Tagged", "tag_ids": [b, a]}
    assert client.post(url, headers=KEY, json=data | {"tag_ids": [a, foreign]}).status_code == 404
    assert not book["TaskTags"] and not book["Tasks"]
    assert client.post(url, headers=KEY, json=data | {"tag_ids": [a, a]}).status_code == 422
    save = storage.save_rows

    def lost_response(*args):
        save(*args)
        raise StorageUnavailable()

    with monkeypatch.context() as patch:
        patch.setattr(storage, "save_rows", lost_response)
        assert client.post(url, headers=KEY, json=data).status_code == 503
    task = client.post(url, headers=KEY, json=data).json()["data"]
    assert task["tag_ids"] == sorted([a, b])
    assert len(book["Tasks"]) == 1 and len(book["TaskTags"]) == 2
    original = {link["tag_id"]: link["id"] for link in book["TaskTags"]}
    assert client.get(url, headers=AUTH, params={"tag_ids": [a, b]}).json()["data"] == [task]
    detail = f"{url}/{task['id']}"
    headers = AUTH | {"If-Match": task["etag"]}
    assert client.patch(detail, headers=headers, json={"tag_ids": [a, foreign]}).status_code == 404
    assert client.get(detail, headers=AUTH).json()["data"] == task
    cleared = client.patch(detail, headers=headers, json={"tag_ids": []}).json()["data"]
    assert not cleared["tag_ids"] and all(row["archived_at"] for row in book["TaskTags"])
    assert client.patch(detail, headers=headers, json={"tag_ids": [a]}).status_code == 409
    restored = client.patch(detail, headers=AUTH | {"If-Match": cleared["etag"]},
                            json={"tag_ids": [a]}).json()["data"]
    assert restored["tag_ids"] == [a]
    assert {link["tag_id"]: link["id"] for link in book["TaskTags"]} == original
    assert client.get(url, headers=AUTH, params={"tag_ids": [a, b]}).json()["data"] == []
    changed = client.patch(detail, headers=AUTH | {"If-Match": restored["etag"]}, json={"title": "Edited"})
    assert changed.json()["data"]["tag_ids"] == [a]
    tag_url = f"{base}/tags/{a}"
    tag_record = client.get(tag_url, headers=AUTH).json()["data"]
    archived = client.patch(tag_url, headers=AUTH | {"If-Match": tag_record["etag"]},
                            json={"archived_at": "2026-12-05T00:00:00Z"})
    assert archived.status_code == 200
    assert client.get(detail, headers=AUTH).json()["data"]["tag_ids"] == [a]
    assert client.post(url, headers=AUTH | {"Idempotency-Key": "archived-tag"},
                       json={"title": "Other", "tag_ids": [a]}).status_code == 404


def test_custom_field_lifecycle(setup):
    client, service, storage = setup
    op = client.post("/api/v1/workspaces", headers=KEY, json={"name": "Fields"}).json()["data"]
    ws = UUID(op["workspace_id"])
    base = f"/api/v1/workspaces/{ws}"
    storage.connected.add(ws)
    resume = f"{base}/operations/{op['id']}/resume"
    client.post(resume, headers=AUTH)
    assert client.post(resume, headers=AUTH).json()["data"]["state"] == "ready"
    fields, tasks = f"{base}/custom-fields", f"{base}/tasks"
    definitions = {}
    options = [{"key": "one", "label": "First"}, {"key": "two", "label": "Second"}]
    for kind in ("Text", "Number", "Date", "Select", "MultiSelect", "Checkbox", "URL"):
        data = {"name": kind, "type": kind}
        if kind in ("Select", "MultiSelect"):
            data["options"] = options
        headers = AUTH | {"Idempotency-Key": kind}
        field = client.post(fields, headers=headers, json=data).json()["data"]
        assert client.post(fields, headers=headers, json=data).json()["data"] == field
        definitions[kind] = field
    valid = ["example", 0, "2028-02-29", "one", ["one", "two"], False, "https://example.org/path"]
    invalid = [False, True, "2027-02-29", "three", ["one", "one"], 1, "https://user@example.org"]
    values = {field["id"]: value for field, value in zip(definitions.values(), valid, strict=True)}
    for field, bad in zip(definitions.values(), invalid, strict=True):
        result = client.post(tasks, headers=KEY, json={"title": "Bad", "custom_values": {field["id"]: bad}})
        assert result.status_code == 422
    assert client.post(tasks, headers=KEY, json={"title": "Bad", "custom_values": {str(uuid4()): 1}}).status_code == 404
    assert not storage.books[ws]["Tasks"] and not storage.books[ws]["CustomValues"]
    body = {"title": "Example", "custom_values": values}
    task = client.post(tasks, headers=KEY, json=body).json()["data"]
    assert task["custom_values"] == values
    url = f"{tasks}/{task['id']}"
    assert client.get(url, headers=AUTH).json()["data"] == task
    assert client.get(tasks, headers=AUTH).json()["data"] == [task]
    assert client.post(tasks, headers=KEY, json=body).json()["data"] == task
    select = definitions["Select"]
    hdr = AUTH | {"If-Match": select["etag"]}
    assert client.patch(f"{fields}/{select['id']}", headers=hdr, json={"options": options[1:]}).status_code == 409
    assert client.patch(f"{fields}/{select['id']}", headers=hdr, json={"type": "Text", "options": []}).status_code == 409
    flag = definitions["Checkbox"]
    required = client.patch(f"{fields}/{flag['id']}", headers=AUTH | {"If-Match": flag["etag"]},
                            json={"required": True}).json()["data"]
    assert required["required"] and client.get(fields, headers=AUTH, params={"type": "Checkbox"}).json()["data"] == [required]
    assert client.post(tasks, headers=AUTH | {"Idempotency-Key": "new"}, json={"title": "Missing"}).status_code == 422
    headers = AUTH | {"If-Match": task["etag"]}
    assert client.patch(url, headers=headers, json={"custom_values": {flag["id"]: None}}).status_code == 422
    text = definitions["Text"]["id"]
    cleared = client.patch(url, headers=headers, json={"custom_values": {text: None}}).json()["data"]
    assert text not in cleared["custom_values"] and cleared["custom_values"][flag["id"]] is False
    field_url = f"{fields}/{text}"
    assert client.patch(field_url, headers=AUTH | {"If-Match": definitions["Text"]["etag"]},
                        json={"required": True}).status_code == 409
    restored = client.patch(url, headers=AUTH | {"If-Match": cleared["etag"]}, json={"custom_values": {text: "updated"}})
    assert restored.json()["data"]["custom_values"][text] == "updated"
    assert len(storage.books[ws]["CustomValues"]) == 7
    assert client.patch(url, headers=headers, json={"custom_values": {text: "stale"}}).status_code == 409
    archived = client.patch(field_url, headers=AUTH | {"If-Match": definitions["Text"]["etag"]},
                            json={"archived_at": "2026-12-05T00:00:00Z"}).json()["data"]
    edit = AUTH | {"If-Match": restored.json()["data"]["etag"]}
    assert client.patch(url, headers=edit, json={"custom_values": {text: "blocked"}}).status_code == 404
    assert client.get(url, headers=AUTH).json()["data"]["custom_values"][text] == "updated"
    assert client.patch(field_url, headers=AUTH | {"If-Match": archived["etag"]}, json={"archived_at": None}).status_code == 200
    service.registry.members[0].role = "member"
    assert client.post(fields, headers=KEY, json={"name": "Denied", "type": "Number"}).status_code == 403


def test_bulk_preview_commit_atomicity_and_replay(setup, monkeypatch):
    client, service, storage = setup
    op = client.post("/api/v1/workspaces", headers=KEY, json={"name": "Bulk test"}).json()["data"]
    ws = UUID(op["workspace_id"])
    base = f"/api/v1/workspaces/{ws}"
    storage.connected.add(ws)
    resume = f"{base}/operations/{op['id']}/resume"
    client.post(resume, headers=AUTH)
    assert client.post(resume, headers=AUTH).json()["data"]["state"] == "ready"
    tasks = f"{base}/tasks"
    ids = [client.post(tasks, headers=AUTH | {"Idempotency-Key": title},
                       json={"title": title}).json()["data"]["id"] for title in ("A", "B")]
    tag = client.post(f"{base}/tags", headers=KEY, json={"name": "Batch"}).json()["data"]["id"]
    change = {"priority_key": "high", "status_key": "done", "add_tag_ids": [tag], "due_date": "2027-02-05"}

    def preview(key, action=change, targets=ids):
        return client.post(tasks + "/bulk/preview", headers=AUTH | {"Idempotency-Key": key},
                           json={"task_ids": targets, "change": action})

    def commit(key, token):
        return client.post(tasks + "/bulk/commit", headers=AUTH | {"Idempotency-Key": key},
                           json={"preview_token": token})

    def read(identifier):
        return client.get(f"{tasks}/{identifier}", headers=AUTH).json()["data"]

    invalid = preview("missing", targets=[ids[0], str(uuid4())]).json()["data"]
    assert invalid["errors"] and invalid["preview_token"] is None
    initial = preview("first").json()["data"]
    assert initial["rows"][0]["after"]["tag_ids"] == [tag]
    assert preview("first").json()["data"] == initial
    assert preview("first", {"archived": True}).status_code == 409
    assert commit("tamper", initial["preview_token"] + "0").status_code == 409
    h = AUTH | {"If-Match": read(ids[1])["etag"]}
    assert client.patch(f"{tasks}/{ids[1]}", json={"title": "Edited"}, headers=h).status_code == 200
    assert commit("stale", initial["preview_token"]).json()["error"]["code"] == "preview_stale"
    assert read(ids[0])["version"] == 1
    fresh = preview("second").json()["data"]
    token = fresh["preview_token"]
    other = service.registry.users["other-user"]
    membership = service.registry.members[0].model_copy(update={"user_id": other.id, "role": "member"})
    service.registry.members.append(membership)
    response = client.post(tasks + "/bulk/commit", json={"preview_token": token},
                           headers={"Authorization": "Bearer other-user", "Idempotency-Key": "other"})
    assert response.json()["error"]["code"] == "preview_stale"
    with monkeypatch.context() as patch:
        patch.setattr("hub.bulk.time.time", lambda: 10**11)
        assert commit("expired", token).status_code == 409
    service.registry.members[0].role = "viewer"
    assert commit("viewer", token).status_code == 403
    service.registry.members[0].role = "owner"
    save = storage.save_rows

    def lose_response(*args):
        save(*args)
        raise StorageUnavailable()

    with monkeypatch.context() as patch:
        patch.setattr(storage, "save_rows", lose_response)
        assert commit("confirmed", token).status_code == 503
    assert commit("confirmed", token).json()["data"] == {"updated_ids": ids, "rejected": []}
    assert commit("another-key", token).status_code == 409
    audit = [row for row in storage.books[ws]["ActivityLogs"] if row.get("action") == "bulk_update"]
    assert [row["entity_id"] for row in audit] == ids
    for row in fresh["rows"]:
        after = read(row["id"])
        assert all(after[k] == v for k, v in row["after"].items())
    remove = preview("remove", {"remove_tag_ids": [tag], "archived": True, "due_date": None}).json()["data"]
    assert commit("clear", remove["preview_token"]).status_code == 200
    assert all(read(i)["archived_at"] and not read(i)["tag_ids"] and read(i)["due_date"] is None for i in ids)
    restore = preview("restore", {"archived": False}).json()["data"]
    assert commit("restore", restore["preview_token"]).status_code == 200
    assert all(read(i)["archived_at"] is None for i in ids)


def test_task_due_range(setup):
    client, _, _ = setup
    op = client.post("/api/v1/workspaces", headers=KEY, json={"name": "Dates"}).json()["data"]
    base = f"/api/v1/workspaces/{op['workspace_id']}"
    client.post(f"{base}/storage/oauth/start", headers=AUTH)
    resume = f"{base}/operations/{op['id']}/resume"
    client.post(resume, headers=AUTH)
    assert client.post(resume, headers=AUTH).json()["data"]["state"] == "ready"
    path = f"{base}/tasks"
    for title, due in [("A", "2028-02-28"), ("B", "2028-02-29"), ("C", "2028-03-01"), ("D", None)]:
        headers = AUTH | {"Idempotency-Key": f"synthetic-date-{title}"}
        assert client.post(path, headers=headers, json={"title": title, "due_date": due}).status_code == 201

    def titles(**params: str) -> set[str]:
        return {row["title"] for row in client.get(path, headers=AUTH, params=params).json()["data"]}

    day = "2028-02-29"
    assert titles() == set("ABCD")
    assert titles(due_from=day) == set("BC")
    assert titles(due_to=day) == set("AB")
    assert titles(due_from=day, due_to=day) == {"B"}
    assert titles(due_from=day, q="C") == {"C"}
    assert client.get(path, headers=AUTH, params={"due_from": day, "due_to": "2028-02-28"}).status_code == 422
    assert client.get(path, headers=AUTH, params={"due_to": "2027-02-29"}).status_code == 422
    params = {"due_from": day, "limit": 1}
    first = client.get(path, headers=AUTH, params=params).json()
    params["cursor"] = first["next_cursor"]
    assert titles(**params) == set("BC") - {first["data"][0]["title"]}
    params["due_from"] = "2028-02-28"
    assert client.get(path, headers=AUTH, params=params).status_code == 400


@pytest.fixture
def completion_workspace(setup):
    client, service, storage = setup
    op = client.post("/api/v1/workspaces", json={"name": "Completion"}, headers=KEY).json()["data"]
    workspace = UUID(op["workspace_id"])
    storage.connected.add(workspace)
    base = f"/api/v1/workspaces/{workspace}"
    resume = f"{base}/operations/{op['id']}/resume"
    client.post(resume, headers=AUTH)
    assert client.post(resume, headers=AUTH).json()["data"]["state"] == "ready"
    tasks = base + "/tasks"
    task = client.post(tasks, headers=KEY, json={"title": "Sample", "status_key": "in_progress"}).json()["data"]
    return client, service, storage, storage.books[workspace], tasks, task


def test_completion_replay_and_filters(completion_workspace, monkeypatch):
    client, _, storage, book, tasks, task = completion_workspace
    url = f"{tasks}/{task['id']}"
    headers = KEY | {"If-Match": task["etag"]}
    save = storage.save_rows

    def lose_response(*args):
        save(*args)
        raise StorageUnavailable()

    monkeypatch.setattr(storage, "save_rows", lose_response)
    assert client.post(url + "/complete", headers=headers).status_code == 503
    monkeypatch.setattr(storage, "save_rows", save)
    done = client.post(url + "/complete", headers=headers).json()["data"]
    assert done["version"] == 2 and done["completed_at"] and done["status_key"] == "done"
    assert not done["ready"]
    assert client.get(tasks, params={"completed": "true", "q": "sample"}, headers=AUTH).json()["data"] == [done]
    assert client.get(tasks, params={"completed": "false"}, headers=AUTH).json()["data"] == []
    different_version = headers | {"If-Match": done["etag"]}
    assert client.post(url + "/complete", headers=different_version).status_code == 409
    assert client.post(url + "/complete", headers=headers | {"Idempotency-Key": "stale"}).status_code == 409
    assert client.post(url + "/complete", headers=different_version | {"Idempotency-Key": "again"}).status_code == 409
    reopened = client.post(url + "/reopen", headers=different_version).json()["data"]
    assert reopened["status_key"] == "todo" and reopened["completed_at"] is None and reopened["ready"]
    assert client.post(url + "/reopen", headers=different_version).json()["data"] == reopened
    assert client.post(url + "/complete", headers=headers).json()["data"] == done
    assert client.get(url, headers=AUTH).json()["data"] == reopened
    assert client.get(tasks, params={"completed": "false"}, headers=AUTH).json()["data"] == [reopened]
    assert [entry["action"] for entry in book["ActivityLogs"]] == ["create", "complete", "reopen"]


def test_completion_guards(completion_workspace):
    client, service, _, book, tasks, task = completion_workspace
    url = f"{tasks}/{task['id']}"
    headers = KEY | {"If-Match": task["etag"]}
    assert client.post(url + "/complete", headers=KEY).status_code == 428
    assert client.post(url + "/complete", headers=AUTH | {"If-Match": task["etag"]}).status_code == 428
    assert client.post(url + "/complete", headers=headers, json={"title": "changed"}).status_code == 422
    assert client.post(url + "/reopen", headers=headers).status_code == 409
    assert client.post(url + "/complete", headers=headers | {"Authorization": "Bearer other-user"}).status_code == 404
    service.registry.members[0].role = "viewer"
    assert client.post(url + "/complete", headers=headers).status_code == 403
    service.registry.members[0].role = "member"
    archived = client.patch(url, headers=headers, json={"archived_at": "2026-12-04T12:00:00Z"}).json()["data"]
    assert client.post(url + "/complete", headers=headers | {"If-Match": archived["etag"]}).status_code == 409
    assert len(book["ActivityLogs"]) == 2


def test_completion_workspace_statuses(completion_workspace):
    import json

    client, _, _, book, tasks, task = completion_workspace
    url = f"{tasks}/{task['id']}"
    headers = KEY | {"If-Match": task["etag"]}
    statuses = next(row for row in book["Settings"] if row["key"] == "statuses")
    options = json.loads(statuses["value"])
    options[0]["key"] = "backlog"
    options[-1]["key"] = "released"
    statuses["value"] = json.dumps(options + [options[-1] | {"key": "shipped"}])
    assert client.post(url + "/complete", headers=headers).status_code == 409
    statuses["value"] = json.dumps(options)
    done = client.post(url + "/complete", headers=headers).json()["data"]
    assert done["status_key"] == "released" and done["completed_at"]
    reopened = client.post(url + "/reopen", headers=KEY | {"If-Match": done["etag"]}).json()["data"]
    assert reopened["status_key"] == "backlog" and reopened["completed_at"] is None


def test_board_settings_and_move(completion_workspace):
    import json

    client, service, _, book, tasks, task = completion_workspace
    settings = tasks.removesuffix("/tasks") + "/settings"
    url = f"{tasks}/{task['id']}"
    entry = next(row for row in book["Settings"] if row["key"] == "statuses")
    options = json.loads(entry["value"])
    custom = options[1] | {"key": "review", "label": "レビュー", "order": -1, "internal": "omit"}
    entry["value"] = json.dumps(options + [custom])
    book["Settings"].append({"key": "unrelated", "value": "omit"})
    assert client.get(settings, headers={"Authorization": "Bearer other-user"}).status_code == 404
    assert client.get(settings, headers={}).status_code == 401
    service.registry.members[0].role = "viewer"
    response = client.get(settings, headers=AUTH)
    assert response.status_code == 200
    result = response.json()["data"]
    assert set(result) == {"statuses", "priorities"}
    assert [s["key"] for s in result["statuses"]] == ["review", "todo", "in_progress", "done"]
    assert "omit" not in response.text
    headers = AUTH | {"If-Match": task["etag"]}
    assert client.patch(url, headers=headers, json={"status_key": "review"}).status_code == 403
    service.registry.members[0].role = "member"
    moved = client.patch(url, headers=headers, json={"status_key": "review"}).json()["data"]
    assert moved["status_key"] == "review" and moved["completed_at"] is None
    assert client.patch(url, headers=headers, json={"status_key": "done"}).status_code == 409
    assert client.get(url, headers=AUTH).json()["data"] == moved


@pytest.mark.parametrize("invalid", [{"key": "todo"}, {"default": True}, {"color": "invalid"}, {"completed": "no"}])
def test_board_rejects_invalid_settings(completion_workspace, invalid):
    import json

    client, _, _, book, tasks, _ = completion_workspace
    entry = next(row for row in book["Settings"] if row["key"] == "statuses")
    options = json.loads(entry["value"])
    options[1].update(invalid)
    entry["value"] = json.dumps(options)
    response = client.get(tasks.removesuffix("/tasks") + "/settings", headers=AUTH)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_settings"


@pytest.mark.parametrize(("zone", "day", "overdue", "due_today"), [
    ("Asia/Tokyo", "2027-01-01", 1, 2),
    ("America/Los_Angeles", "2026-12-31", 0, 1),
])
def test_dashboard_dates_and_progress(completion_workspace, monkeypatch, zone, day, overdue, due_today):
    from datetime import datetime
    from unittest.mock import Mock

    client, service, storage, book, tasks, task = completion_workspace
    ws = next(iter(service.registry.workspaces))
    service.registry.workspaces[ws].timezone = zone
    frozen = Mock()
    frozen.now.return_value = datetime.fromisoformat("2026-12-31T15:00:00+00:00")
    monkeypatch.setattr("hub.service.datetime", frozen)

    def add(title, due, state="todo", priority="normal"):
        response = client.post(tasks, headers=AUTH | {"Idempotency-Key": title}, json={
            "title": title, "description": "omitted detail", "status_key": state,
            "due_date": due, "priority_key": priority,
        })
        assert response.status_code == 201
        return response.json()["data"]

    add("yesterday", "2026-12-31", "in_progress")
    add("today-normal", "2027-01-01")
    add("today-high", "2027-01-01", "todo", "high")
    add("future", "2027-01-02")
    add("done", "2026-12-20", "done")
    old = add("archived", "2026-12-20", "in_progress")
    response = client.patch(f"{tasks}/{old['id']}", headers=AUTH | {"If-Match": old["etag"]},
                            json={"archived_at": "2026-12-31T12:00:00Z"})
    assert response.status_code == 200
    read = Mock(wraps=storage.read_rows)
    monkeypatch.setattr(storage, "read_rows", read)
    endpoint = tasks.removesuffix("/tasks") + "/dashboard"
    assert client.get(endpoint).status_code == 401
    assert client.get(endpoint, headers={"Authorization": "Bearer other-user"}).status_code == 404
    read.assert_not_called()
    service.registry.members[0].role = "viewer"
    result = client.get(endpoint, headers=AUTH)
    assert result.status_code == 200 and "omitted detail" not in result.text
    assert read.call_count == 1 and read.call_args.args[1] == ["Tasks", "Settings", "Projects"]
    data = result.json()["data"]
    assert data["today"] == day and data["timezone"] == zone
    assert (data["total"], data["completed"], data["in_progress"]) == (6, 1, 2)
    assert (data["overdue"], data["due_today"]) == (overdue, due_today)
    assert data["status_counts"] == {"todo": 3, "in_progress": 2, "done": 1}
    assert [t["title"] for t in data["open_tasks"]] == [
        "yesterday", "today-high", "today-normal", "future", task["title"],
    ]
    assert data["open_tasks"][0]["groups"] == ["overdue" if overdue else "today", "in_progress"]
    assert data["open_tasks"][-1]["groups"] == ["in_progress"]
    book["Tasks"][0]["title"] = "manual change"
    assert client.get(endpoint, headers=AUTH).status_code == 409


def test_dashboard_empty_and_large(completion_workspace):
    from datetime import UTC, datetime

    from hub.dashboard import summarize
    from hub.tasks import task_settings

    _, _, _, book, _, _ = completion_workspace
    settings = task_settings(book["Settings"])
    now = datetime.now(UTC)
    empty = summarize([], settings, "UTC", now)
    assert empty.total == empty.completed == 0 and not empty.open_tasks
    rows = [book["Tasks"][0] | {"id": str(uuid4())} for _ in range(125)]
    result = summarize(rows, settings, "UTC", now)
    assert len(result.open_tasks) == result.total == result.in_progress == 125


def test_work_report_and_import(completion_workspace):
    client, service, _, book, tasks, task = completion_workspace
    base = tasks.removesuffix("/tasks")
    batch = {"csv-v1-" + "c" * 64 + "-1": dict(title="Old", description="", status_key="done",
             priority_key="normal", due_date=None, completion_day="2026-11-30")}
    assert client.post(tasks + "/import", headers=AUTH, json=batch).json()["data"]["created"] == 1
    assert client.post(tasks + "/import", headers=AUTH, json=batch).json()["data"]["skipped"] == 1
    assert book["Tasks"][-1]["completed_at"] == "2026-11-30T12:00:00+09:00"
    url = base + "/reports/context?kind=weekly&start_date=2026-11-24"
    stats = client.get(url, headers=AUTH).json()["data"]
    assert stats["completed"] == ["Old"] and stats["end_date"] == "2026-12-01"
    report = dict(kind="weekly", start_date="2026-11-24", title="Summary", body="done", counts_hash=stats["counts_hash"])
    work = dict(task_id=task["id"], work_date="2026-11-30", minutes=42)
    for _ in range(2):
        assert client.post(base + "/time-entries", headers=KEY, json=work).status_code == 201
    assert client.post(base + "/reports", headers=KEY, json=report).status_code == 409
    stats = client.get(url, headers=AUTH).json()["data"]
    assert stats["actual_minutes"] == 42
    report["counts_hash"] = stats["counts_hash"]
    for _ in range(2):
        assert client.post(base + "/reports", headers=KEY, json=report).status_code == 201
    records = client.get(base + "/reports", headers=AUTH).json()["data"]
    assert len(records) == 1
    saved = records[0]
    edit = {"title": "Edited", "body": "Notes"}
    path = base + "/reports/" + saved["id"]
    assert client.patch(path, headers=AUTH, json=edit).status_code == 428
    assert client.patch(path, headers=AUTH | {"If-Match": saved["etag"]}, json=edit).status_code == 200
    assert client.patch(path, headers=AUTH | {"If-Match": saved["etag"]}, json=edit).status_code == 409
    service.registry.members[0].role = "viewer"
    for path, body in [("/time-entries", work), ("/reports", report), ("/tasks/import", batch)]:
        assert client.post(base + path, headers=KEY, json=body).status_code == 403


def test_task_options_and_csv_preview(completion_workspace):
    client, service, _, book, tasks, task = completion_workspace
    base = tasks.removesuffix("/tasks")
    tag = client.post(base + "/tags", headers=KEY, json={"name": "Demo"}).json()["data"]
    choices = client.get(base + "/task-options", headers=AUTH).json()["data"]
    assert choices["tags"][0]["id"] == tag["id"]
    assert choices["tasks"] == [{"id": task["id"], "title": task["title"]}]
    assert client.get(base + "/task-options", headers={"Authorization": "Bearer other-user"}).status_code == 404
    from hub.imports import HEADER
    content = ",".join(HEADER) + "\n" + "Work,,,,完了,2026/12/17,低,,\n" * 460
    preview = tasks + "/import/preview"
    result = client.post(preview, headers=AUTH, json=content).json()["data"]
    assert len(result) == 460 and len(book["Tasks"]) == 1
    assert client.post(tasks + "/import", headers=AUTH, json=result).status_code == 422
    assert client.post(preview, headers=AUTH, json=content.replace("12/17", "13/17")).status_code == 422
    service.registry.members[0].role = "member"
    assert client.post(preview, headers=AUTH, json=content).status_code == 403


def test_google_api_retries_quota_errors(monkeypatch):
    from unittest.mock import Mock

    import httpx

    from hub.google import GoogleAPI

    api = GoogleAPI(Mock())
    api.RETRY_DELAYS = (0.0, 0.0)
    responses = [httpx.Response(429, request=httpx.Request("POST", "https://x")),
                 httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", "https://x"))]
    monkeypatch.setattr(api, "send", lambda *a, **k: responses.pop(0))
    assert api.request("POST", "https://x") == {"ok": True}
    failures = [httpx.Response(503, request=httpx.Request("POST", "https://x"))]
    monkeypatch.setattr(api, "send", lambda *a, **k: failures.pop(0))
    with pytest.raises(StorageUnavailable):
        api.request("POST", "https://x")  # writes are not retried on server errors (result unknown)
