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
    await page.getByText("CSVからタスクを取り込む").click();
    const csv = "タスク,日付,期限・締切日,TODO,ステータス,完了日,優先度,備考・メモ,フェーズ\n" +
      "先週の作業,,,,完了,2026/11/30,高,,\n今週の作業,,,,進行中,,中,,";
    const upload = () => page.getByLabel("タスク一覧のCSV").setInputFiles({
      name: "tasks.csv", mimeType: "text/csv", buffer: Buffer.from(csv),
    });
    page.on("dialog", dialog => dialog.accept());
    await upload();
    await page.getByLabel("取り込み範囲").selectOption("open");
    await page.getByText(/対象 1件/).waitFor();
    await page.getByLabel("取り込み範囲").selectOption("all");
    await page.getByText(/対象 2件/).waitFor();
    await page.getByRole("button", { name: "取り込みを実行" }).click();
    await page.getByText("新規 2件、登録済み 0件").waitFor();
    await upload();
    await page.getByRole("button", { name: "取り込みを実行" }).click();
    await page.getByText("新規 0件、登録済み 2件").waitFor();
    // The list shows open tasks by default; the imported done task needs the "all" filter.
    await page.getByLabel("完了状態で絞り込み").selectOption({ label: "すべて" });
    const row = page.getByRole("listitem").filter({ has: page.getByRole("heading", { name: "先週の作業" }) });
    await row.getByRole("button", { name: "編集", exact: true }).click();
    await page.getByLabel("親タスク").selectOption({ label: "今週の作業" });
    await page.getByLabel("見積もり（分）").fill("90");
    await page.getByLabel("新規タグ名").fill("公開");
    await page.getByRole("button", { name: "タグを作成して選択" }).click();
    await page.getByLabel("公開", { exact: true }).waitFor();
    await page.getByRole("button", { name: "保存", exact: true }).click();
    await page.getByText("タスクを更新しました。").waitFor();
    await page.reload();
    await page.getByLabel("完了状態で絞り込み").selectOption({ label: "すべて" });
    await row.getByRole("button", { name: "編集", exact: true }).click();
    await page.getByLabel("公開", { exact: true }).waitFor();
    assert(await page.getByLabel("公開", { exact: true }).isChecked());
    assert(await page.getByLabel("親タスク").inputValue());
    await page.getByRole("button", { name: "キャンセル" }).click();
    await row.getByText("タスク詳細").click();
    await row.getByText(/見積もり 90分/).waitFor();
    await row.getByLabel("作業日").fill("2026-11-30");
    await row.getByLabel("作業時間（分）").fill("35");
    await row.getByRole("button", { name: "時間を記録" }).click();
    await row.getByText("作業時間を記録しました。").waitFor();
    await page.getByText("日報・週報", { exact: true }).click();
    await page.getByLabel("集計開始日").fill("2026-11-30");
    await page.getByRole("button", { name: "集計する" }).click();
    await page.getByText(/1日 · 完了 1件 · 35分/).waitFor();
    assert.equal(await page.getByLabel("報告本文").inputValue(),
      "プロジェクト未所属:\n - 先週の作業【完了】\n - 今週の作業【進行中】\n");
    await page.getByLabel("報告本文").fill("週の振り返り");
    await page.getByRole("button", { name: "報告を保存" }).click();
    await page.getByText("報告を保存しました。").waitFor();
    await page.reload();
    await page.getByText("日報・週報", { exact: true }).click();
    await page.getByRole("button", { name: "保存済みの報告を表示" }).click();
    await page.getByText(/· 日報 2026-11-30/).click();
    await page.locator("p").filter({ hasText: "週の振り返り" }).waitFor();
    await page.getByText("報告を編集").click();
    await page.getByLabel("保存済み本文").fill("修正した日報");
    await page.getByRole("button", { name: "報告を更新" }).click();
    await page.getByText("報告を更新しました。").waitFor();
    await page.getByText(/· 日報 2026-11-30/).click();
    await page.locator("p").filter({ hasText: "修正した日報" }).waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await context.close();
    console.log("Report and import passed", width);
  }
} finally {
  await browser.close();
}
