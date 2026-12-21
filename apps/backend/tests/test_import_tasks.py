import asyncio
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from hub.imports import HEADER
from scripts.import_tasks import preview, submit


def test_preview(tmp_path: Path) -> None:
    path = tmp_path / "tasks.csv"
    line = 'Task,2026/1/1,2026/2/3,Action,保留,,高,"line1\nline2",Step'
    path.write_text("\ufeff" + ",".join(HEADER) + "\n" + line + "\n" + line, encoding="utf-8")
    plan = preview(path)
    assert len(plan) == 2 and plan == preview(path)
    task = next(iter(plan.values()))
    assert task.status_key == "todo" and task.priority_key == "high"
    assert str(task.due_date) == "2026-02-03" and "保留" in task.description and "line2" in task.description
    for bad in [line.replace("保留", "Unknown"), line.replace("2/3", "2/31"), "bad"]:
        path.write_text(",".join(HEADER) + "\n" + line + "\n" + bad, encoding="utf-8")
        with pytest.raises(ValueError, match="CSV"):
            preview(path)


def test_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "tasks.csv"
    path.write_text(",".join(HEADER) + "\nA,,,,完了,,低,,\nB,,,,進行中,,中,,", encoding="utf-8")
    tasks = preview(path)
    tasks = {str(i): next(iter(tasks.values())) for i in range(51)}
    workspace = uuid4()
    keys: list[list[str]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": {"role": "owner", "provisioning": "ready"}})
        import json
        keys.append(list(json.loads(request.content)))
        return httpx.Response(503 if len(keys) == 2 else 201)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="http://localhost") as client:
            monkeypatch.setattr("builtins.input", lambda _: "")
            await submit(client, workspace, tasks)
            assert not keys
            monkeypatch.setattr("builtins.input", lambda _: "IMPORT")
            with pytest.raises(ValueError, match="50件"):
                await submit(client, workspace, tasks)
            await submit(client, workspace, tasks)
            assert keys == [list(tasks)[:50], list(tasks)[50:]] * 2

    asyncio.run(run())


def test_import_with_sheets_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock
    from uuid import UUID

    from pydantic import SecretStr

    from hub.api import build_api
    from hub.config import Config
    from hub.demo import DEMO_USER, DemoStorage, MemoryRegistry
    from hub.google import Book
    from hub.models import CreateWorkspace, Principal
    from hub.service import WorkspaceService
    from hub.sheets_auth import CredentialStore, SheetsAuth, encode_password
    from scripts.import_tasks import apply

    config = Config("google", "unit-test", "http://localhost:3000")
    book = Mock(spec=Book)
    password = "synthetic-test-password"
    book.rows_many.return_value = {
        "Users": [DEMO_USER.model_dump(mode="json") | {"username": "owner"}],
        "PasswordCredentials": [{"user_id": str(DEMO_USER.id), "password_hash": encode_password(SecretStr(password))}],
    }
    storage = DemoStorage()
    service = WorkspaceService(config.environment, MemoryRegistry(), storage, frozenset({DEMO_USER.id}))
    actor = Principal(environment=config.environment, user=DEMO_USER, source="rest")
    op = service.create(actor, CreateWorkspace(name="Test"), "test-import")
    workspace = UUID(str(op.workspace_id))
    storage.connected.add(workspace)
    service.resume(actor, workspace, op.id)
    app = build_api(config, service, demo=storage, sheets_auth=SheetsAuth(CredentialStore(book)))
    monkeypatch.setattr("hub.main.create_app", lambda: app)
    monkeypatch.setattr("scripts.import_tasks.getpass", lambda _: password)
    monkeypatch.setattr("builtins.input", lambda _: "IMPORT")
    path = tmp_path / "tasks.csv"
    path.write_text(",".join(HEADER) + "\nA,,,,完了,,低,,\nB,,,,進行中,,中,,", encoding="utf-8")
    for _ in range(2):
        asyncio.run(apply(workspace, preview(path), "owner", config.base_url))
    assert len(storage.books[workspace]["Tasks"]) == 2
