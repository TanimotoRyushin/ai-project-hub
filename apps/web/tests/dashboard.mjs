import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { chromium } from "playwright";

const origin = process.env.TEST_ORIGIN ?? "http://localhost:3000";
assert(["localhost", "127.0.0.1"].includes(new URL(origin).hostname));
assert.equal((await (await fetch(new URL("/api/config", origin))).json()).demo, true);
const browser = await chromium.launch();
try {
  for (const width of [1280, 390]) {
    const context = await browser.newContext({ viewport: { width, height: 830 } });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const button = name => page.getByRole("button", { name, exact: true });
    const list = page.getByRole("region", { name: "対象タスク" });
    const metric = name => page.getByRole("group", { name: "タスクの絞り込み" }).getByRole("button", { name });
    const workspace = "Dashboard test " + randomUUID();
    await page.goto(origin);
    await button("デモを開く").click();
    await page.getByLabel("名前", { exact: true }).fill(workspace);
    await button("作成").click();
    const card = page.getByRole("listitem").filter({ has: page.getByRole("heading", { name: workspace, exact: true }) });
    await card.getByRole("button", { name: "Google を接続" }).click();
    const link = card.getByRole("link", { name: "ダッシュボードを開く" });
    await link.waitFor();
    const reads = [];
    page.on("request", req => {
      const path = new URL(req.url()).pathname;
      if (/\/api\/v1\/workspaces\/[^/]+\//.test(path)) reads.push(path.split("/").at(-1));
    });
    await link.click();
    await list.getByText("タスクはまだありません。一覧から作成できます。").waitFor();
    assert.deepEqual(reads, ["dashboard"]);
    const today = await page.locator(".summary-bar time").getAttribute("datetime");
    const date = days => new Date(Date.parse(today) + days * 86400000).toISOString().slice(0, 10);
    const endpoint = origin + new URL(page.url()).pathname.replace("/w/", "/api/v1/workspaces/") + "/tasks";
    const headers = { Authorization: "Bearer demo-owner" };
    const created = await context.request.post(endpoint.replace(/\/tasks$/, "/projects"), {
      headers: { ...headers, "Idempotency-Key": randomUUID() }, data: { name: "サイト改修" } });
    assert.equal(created.status(), 201);
    const projectId = (await created.json()).data.result_refs.project_id;
    async function add(title, days, status_key = "todo", priority_key = "normal", project_id = null) {
      const result = await context.request.post(endpoint, {
        headers: { ...headers, "Idempotency-Key": randomUUID() },
        data: { title, due_date: days == null ? null : date(days), status_key, priority_key, description: title + "の詳細", project_id },
      });
      assert.equal(result.status(), 201);
      return (await result.json()).data;
    }
    const late = await add("トップページの原稿確認", -1, "todo", "high", projectId);
    await add("スマートフォン表示の調整", 0, "in_progress", "high");
    await add("お問い合わせフォームの動作確認", 0);
    await add("公開手順のレビュー", 2, "in_progress");
    await add("更新マニュアルの作成", null, "todo", "low");
    for (const title of ["構成案の作成", "素材の選定", "デザインの確定"]) await add(title, -3, "done");
    await button("再読み込み").click();
    await page.getByText("8件中 3件完了").waitFor();
    assert.equal(await page.locator(".progress-ring strong").innerText(), "38%");
    assert.equal(await list.getByRole("listitem").count(), 5);
    const row = title => list.getByRole("listitem").filter({ hasText: title });
    await row("トップページの原稿確認").getByText("サイト改修", { exact: true }).waitFor();
    await row("更新マニュアルの作成").getByText("プロジェクト未所属", { exact: true }).waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await metric("期限超過").click();
    assert.equal(await list.getByRole("listitem").count(), 1);
    await metric("進行中").click();
    assert.equal(await list.getByRole("listitem").count(), 2);
    await metric("今日が期限").press("Enter");
    assert.equal(await list.getByRole("listitem").count(), 2);
    assert.deepEqual(reads, ["dashboard", "dashboard"]);
    await list.getByRole("button", { name: /スマートフォン表示/ }).press("Enter");
    await list.getByText("スマートフォン表示の調整の詳細").waitFor();
    await button("完了にする").press("Enter");
    await page.getByText("8件中 4件完了").waitFor();
    assert.equal(await list.getByRole("listitem").count(), 1);
    assert.equal(await metric("今日が期限").getAttribute("aria-pressed"), "true");
    const changed = await context.request.patch(endpoint + "/" + late.id, {
      headers: { ...headers, "If-Match": late.etag }, data: { title: "修正した原稿の確認" },
    });
    assert.equal(changed.status(), 200);
    await metric("期限超過").click();
    await list.getByRole("button", { name: /トップページ/ }).click();
    await list.getByRole("alert").waitFor();
    assert.equal(await button("完了にする").count(), 0);
    await list.getByRole("button", { name: "再読み込み" }).click();
    await list.getByText("修正した原稿の確認").waitFor();
    await button("一覧").click();
    await page.getByRole("heading", { name: "修正した原稿の確認" }).waitFor();
    const input = page.getByLabel("タイトル", { exact: true });
    await input.fill("書きかけ");
    for (let i = 1; i <= 5; i++) await add("追加項目" + i, i);
    const beforePaging = reads.length;
    await button("ダッシュボード").click();
    await list.getByRole("button", { name: "次へ" }).click();
    assert.equal(await list.getByRole("listitem").count(), 1);
    await list.getByText("更新マニュアルの作成").waitFor();
    assert.deepEqual(reads.slice(beforePaging), ["dashboard"]);
    await button("一覧").click();
    assert.equal(await input.inputValue(), "書きかけ");
    await button("カンバン").click();
    await page.getByRole("region", { name: "カンバンボード" }).waitFor();
    const beforeDashboard = reads.length;
    await button("ダッシュボード").click();
    await list.getByText("修正した原稿の確認").waitFor();
    assert.deepEqual(reads.slice(beforeDashboard), ["dashboard"]);
    await page.route("**/api/v1/workspaces", async route => {
      const response = await route.fetch();
      const result = await response.json();
      result.data.forEach(row => { row.role = "viewer"; });
      await route.fulfill({ response, json: result });
    });
    await page.reload();
    await list.getByRole("button", { name: /修正した原稿/ }).click();
    await list.getByText("トップページの原稿確認の詳細").waitFor();
    assert.equal(await button("完了にする").count(), 0);
    assert.deepEqual(errors, []);
    await context.close();
    console.log(`Dashboard workflow passed at ${width}px`);
  }
} finally {
  await browser.close();
}
