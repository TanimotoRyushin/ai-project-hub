"""Preview the nine-column task export locally, then optionally use the authenticated app."""
from getpass import getpass
from pathlib import Path
from uuid import UUID

import httpx

from hub.imports import ImportedTask, parse_csv


def preview(path: Path) -> dict[str, ImportedTask]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return parse_csv(stream)


async def submit(client: httpx.AsyncClient, workspace: UUID, tasks: dict[str, ImportedTask]) -> None:
    path = f"/api/v1/workspaces/{workspace}"
    target = (await client.get(path)).raise_for_status().json()["data"]
    if target["role"] != "owner" or target["provisioning"] != "ready":
        raise ValueError("初期化済みの自分のワークスペースを指定してください。")
    if input(f"取り込み先 {workspace}（未所属）に登録するには IMPORT と入力 ") != "IMPORT":
        print("取り込みを中止しました。")
        return
    items = list(tasks.items())
    for count in range(0, len(items), 50):
        batch = {key: task.model_dump(mode="json") for key, task in items[count:count + 50]}
        try:
            result = await client.post(path + "/tasks/import", json=batch)
            result.raise_for_status()
        except httpx.HTTPError:
            raise ValueError(f"{count}件まで確認済み。接続・設定・必須項目を確認し、同じCSVで再実行してください。") from None
    print(f"再送分を含めて{len(tasks)}件の登録を確認しました。")


async def apply(workspace: UUID, tasks: dict[str, ImportedTask], username: str, origin: str) -> None:
    from hub.main import create_app

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url=origin,
                                headers={"Origin": origin}) as client:
        response = await client.post("/api/v1/auth/password",
                                     json={"username": username, "password": getpass("アプリのパスワード ")})
        client.headers["X-CSRF-Token"] = response.raise_for_status().json()["data"]["csrf_token"]
        await submit(client, workspace, tasks)
