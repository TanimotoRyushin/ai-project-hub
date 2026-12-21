import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { chromium } from "playwright";

const origin = process.env.TEST_ORIGIN ?? "http://localhost:3000";
assert(["localhost", "127.0.0.1"].includes(new URL(origin).hostname));
assert.equal((await (await fetch(new URL("/api/config", origin))).json()).demo, true);
const browser = await chromium.launch();
try {
  for (const width of [1280, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 800 } });
    const page = await context.newPage();
    page.on("pageerror", error => console.error(error.message));
    page.setDefaultTimeout(12000);
    const workspace = "Web test " + randomUUID();
    await page.goto(origin);
    await page.getByRole("button", { name: "デモを開く" }).click();
    await page.getByLabel("名前", { exact: true }).fill(workspace);
    await page.getByRole("button", { name: "作成", exact: true }).click();
    const card = page.getByRole("listitem").filter({ has: page.getByRole("heading", { name: workspace, exact: true }) });
    await card.getByRole("button", { name: "Google を接続" }).click();
    await card.getByRole("link", { name: "タスク一覧を開く" }).click();
    await page.getByRole("heading", { name: "タスク一覧", exact: true }).waitFor();
    await page.getByLabel("タイトル", { exact: true }).fill("Original task");
    await page.waitForFunction(() => !document.querySelector(".create button")?.disabled);
    await page.getByRole("button", { name: "作成", exact: true }).press("Enter");
    await page.getByRole("heading", { name: "Original task" }).waitFor();
    await page.reload();
    await page.getByRole("button", { name: "編集", exact: true }).press("Enter");
    await page.getByLabel("タイトル", { exact: true }).fill("Draft task");
    const endpoint = new URL(page.url()).pathname.replace("/w/", "/api/v1/workspaces/") + "/tasks";
    const headers = { Authorization: "Bearer demo-owner" };
    const { data: [saved] } = await (await context.request.get(origin + endpoint, { headers })).json();
    const external = await context.request.patch(origin + endpoint + "/" + saved.id, {
      headers: { ...headers, "If-Match": saved.etag }, data: { title: "Concurrent task" },
    });
    assert.equal(external.status(), 200);
    await page.getByRole("button", { name: "保存", exact: true }).press("Enter");
    await page.getByRole("region", { name: "保存済みの内容" }).getByText("Concurrent task", { exact: false }).waitFor();
    assert.equal(await page.getByLabel("タイトル", { exact: true }).inputValue(), "Draft task");
    await page.getByRole("button", { name: "この版に入力内容を適用する" }).press("Enter");
    await page.getByRole("button", { name: "保存", exact: true }).press("Enter");
    await page.getByRole("heading", { name: "Draft task" }).waitFor();
    const completion = page.getByLabel("完了状態で絞り込み");
    const complete = page.getByRole("button", { name: "完了", exact: true });
    const reopen = page.getByRole("button", { name: "未完了に戻す", exact: true });
    await completion.selectOption("false");
    await complete.waitFor();
    await page.getByLabel("タイトル", { exact: true }).fill("Pending draft");
    await complete.press("Enter");
    await page.getByText("タスクを完了しました。").waitFor();
    await page.getByText("未完了のタスクはありません。").waitFor();
    assert.equal(await page.getByLabel("タイトル", { exact: true }).inputValue(), "Pending draft");
    await completion.selectOption("true");
    await reopen.waitFor();
    assert(await page.locator(".task-done time").getAttribute("datetime"));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.reload();
    await completion.selectOption("true");
    await reopen.press("Enter");
    await page.getByText("タスクを未完了に戻しました。").waitFor();
    await completion.selectOption("false");
    await complete.waitFor();
    assert.equal(await page.locator(".task-done time").count(), 0);
    await page.getByLabel("タスクを検索").fill("missing");
    await page.getByRole("button", { name: "検索", exact: true }).click();
    await page.getByText("検索条件に一致するタスクはありません。").waitFor();
    await page.getByLabel("タスクを検索").fill("");
    await page.getByRole("button", { name: "検索", exact: true }).click();
    await page.getByRole("button", { name: "アーカイブ", exact: true }).click();
    await page.getByText("未完了のタスクはありません。").waitFor();
    await page.getByRole("button", { name: "アーカイブ済み" }).click();
    const restore = page.getByRole("button", { name: "復元", exact: true });
    await restore.waitFor();
    assert.equal(await complete.count(), 0);
    await restore.press("Enter");
    await page.getByText("未完了のタスクはありません。").waitFor();
    await page.getByRole("button", { name: "使用中", exact: true }).click();
    await page.getByRole("heading", { name: "Draft task" }).waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const another = await context.request.post(origin + endpoint, {
      headers: { ...headers, "Idempotency-Key": randomUUID() },
      data: { title: "Second card", status_key: "in_progress", priority_key: "high", due_date: "2027-04-25" },
    });
    assert.equal(another.status(), 201);
    // Simulate a small API page to exercise the board cursor without seeding 101 tasks.
    await page.route("**/tasks?*", async route => {
      const url = new URL(route.request().url());
      if (url.searchParams.get("limit") === "100") url.searchParams.set("limit", "1");
      await route.continue({ url: url.href });
    });
    await page.getByLabel("タイトル", { exact: true }).fill("Unsaved title");
    await page.getByRole("button", { name: "カンバン", exact: true }).click();
    const board = page.getByRole("region", { name: "カンバンボード" });
    const column = name => board.getByRole("region", { name, exact: true });
    const cardTitle = name => page.getByRole("heading", { name, exact: true });
    const taskIn = name => column(name).getByRole("heading", { name: "Draft task", exact: true });
    await taskIn("未着手").waitFor();
    await column("進行中").getByText("Second card").waitFor();
    assert.equal(await board.getByRole("listitem").count(), 2);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (width > 720) {
      const card = column("未着手").getByRole("listitem").filter({ has: cardTitle("Draft task") });
      await card.dragTo(column("進行中"));
    } else {
      assert(await board.evaluate(el => el.scrollWidth > el.clientWidth));
      await board.getByLabel("Draft task の状態").selectOption("in_progress");
    }
    await taskIn("進行中").waitFor();
    const state = board.getByLabel("Draft task の状態");
    await state.press("ArrowDown");
    await taskIn("完了").waitFor();
    assert.equal((await (await context.request.get(origin + endpoint + "/" + saved.id, { headers })).json()).data.status_key, "done");
    await page.getByLabel("タスクを検索").fill("Draft");
    await page.getByRole("button", { name: "検索", exact: true }).click();
    await board.getByText("Second card").waitFor({ state: "hidden" });
    await taskIn("完了").waitFor();
    const current = (await (await context.request.get(origin + endpoint + "/" + saved.id, { headers })).json()).data;
    const change = await context.request.patch(origin + endpoint + "/" + saved.id, {
      headers: { ...headers, "If-Match": current.etag }, data: { description: "Newer version" },
    });
    assert.equal(change.status(), 200);
    await state.selectOption("todo");
    await page.getByRole("alert").filter({ hasText: "タスクが更新されています" }).waitFor();
    await taskIn("完了").waitFor();
    await page.getByRole("button", { name: "一覧を再取得" }).click();
    await board.getByText("Newer version").waitFor();
    await state.selectOption("todo");
    await taskIn("未着手").waitFor();
    await page.getByRole("button", { name: "一覧", exact: true }).click();
    await cardTitle("Draft task").waitFor();
    assert.equal(await page.getByLabel("タイトル", { exact: true }).inputValue(), "Unsaved title");
    assert.equal(await page.getByLabel("タスクを検索").inputValue(), "Draft");
    assert.equal(await page.locator(".task-done").count(), 0);
    await page.getByRole("button", { name: "カンバン", exact: true }).click();
    await page.getByRole("button", { name: "＋ タスクを追加" }).click();
    await page.getByRole("button", { name: "作成", exact: true }).click();
    await column("未着手").getByRole("heading", { name: "Unsaved title" }).waitFor();

    await page.getByLabel("新規プロジェクト名").fill("新サイト");
    await page.getByRole("button", { name: "プロジェクトを作成" }).click();
    await page.getByText("プロジェクトを作成し、表示対象にしました。").waitFor();
    await board.getByText("Second card").waitFor({ state: "hidden" });
    await page.getByRole("button", { name: "一覧", exact: true }).click();
    await page.getByText("プロジェクト詳細 · 新サイト").click();
    await page.getByLabel("目的", { exact: true }).fill("操作性の改善");
    await page.getByRole("button", { name: "プロジェクトを保存" }).click();
    await page.getByText("プロジェクトを保存しました。").waitFor();
    await page.getByText("プロジェクト詳細 · 新サイト").click();
    await page.getByLabel("タイトル", { exact: true }).fill("公開準備");
    await page.getByRole("button", { name: "作成", exact: true }).click();
    await cardTitle("公開準備").waitFor();
    await page.getByText("タスク詳細", { exact: true }).click();
    await page.getByText("着手可能", { exact: true }).waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.getByRole("button", { name: "編集", exact: true }).click();
    await page.getByLabel("所属プロジェクト").selectOption("");
    await page.getByRole("button", { name: "保存", exact: true }).click();
    await page.getByText("タスクを更新しました。").waitFor();
    await page.getByText("未完了のタスクはありません。").waitFor();
    await page.getByLabel("表示するプロジェクト").selectOption("");
    await cardTitle("公開準備").waitFor();

    // Simulate workspace-specific labels and a viewer-only account.
    await page.route("**/api/v1/workspaces", async route => {
      const response = await route.fetch();
      const result = await response.json();
      result.data.forEach(row => { row.role = "viewer"; });
      await route.fulfill({ response, json: result });
    });
    await page.route("**/settings", async route => {
      const response = await route.fetch();
      const result = await response.json();
      result.data.statuses[0].label = "受付";
      await route.fulfill({ response, json: result });
    });
    await page.reload();
    await page.getByRole("button", { name: "カンバン", exact: true }).click();
    await taskIn("受付").waitFor();
    assert.equal(await board.getByRole("combobox").count(), 0);
    assert.equal(await board.locator('[draggable="true"]').count(), 0);
    assert.equal(await page.getByRole("button", { name: "＋ タスクを追加" }).count(), 0);
    await context.close();
    console.log(`Task list workflow passed at ${width}px`);
  }
} finally {
  await browser.close();
}
