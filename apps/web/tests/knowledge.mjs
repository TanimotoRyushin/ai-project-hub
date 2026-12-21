// Phase 5-7 panels: AI sharing, recurring tasks, time summary, data integrity. Run against the local demo.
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
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("dialog", dialog => dialog.accept());
    page.setDefaultTimeout(12000);
    const workspace = "Knowledge " + randomUUID();
    await page.goto(origin);
    await page.getByRole("button", { name: "デモを開く" }).click();
    await page.getByLabel("名前", { exact: true }).fill(workspace);
    await page.getByRole("button", { name: "作成", exact: true }).click();
    const card = page.getByRole("listitem").filter({ has: page.getByRole("heading", { name: workspace, exact: true }) });
    await card.getByRole("button", { name: "Google を接続" }).click();
    await card.getByRole("link", { name: "タスク一覧を開く" }).click();
    await page.getByRole("heading", { name: "タスク一覧", exact: true }).waitFor();

    await page.getByLabel("新規プロジェクト名").fill("共有テスト");
    await page.getByRole("button", { name: "プロジェクトを作成" }).click();
    await page.getByLabel("表示するプロジェクト").selectOption({ label: "共有テスト" });

    // Handoff, decision, asset, link
    const panel = page.locator("details.knowledge");
    await panel.locator("summary").first().click();
    await panel.getByText("引き継ぎはまだありません。").waitFor();
    await panel.getByLabel("引き継ぎの要約").fill("設計まで完了");
    await panel.getByLabel("次の作業（1行に1件）").fill("実装\nレビュー");
    await panel.getByRole("button", { name: "引き継ぎを保存" }).click();
    await panel.getByText("次の作業: 実装 / レビュー").waitFor();

    await panel.getByText("決定事項", { exact: true }).click();
    await panel.getByLabel("決定のタイトル").fill("保存先");
    await panel.getByLabel("背景").fill("共通化したい");
    await panel.getByLabel("決定内容").fill("Driveを使う");
    await panel.getByLabel("理由").fill("利用中のため");
    await panel.getByRole("button", { name: "決定を記録" }).click();
    await panel.getByText("採択 · 保存先").waitFor();

    await panel.getByText("資料（Google Drive）").click();
    await panel.getByLabel("新しいテキスト資料の名前").fill("設計メモ");
    await panel.getByLabel("本文", { exact: true }).fill("構成案の本文");
    await panel.getByRole("button", { name: "Driveに作成" }).click();
    await panel.getByRole("button", { name: "本文を表示" }).click();
    await panel.locator(".asset-text").getByText("構成案の本文").waitFor();

    await panel.getByText("外部リンク", { exact: true }).click();
    await panel.getByLabel("リンク名").fill("仕様");
    await panel.getByLabel("URL").fill("https://example.org/spec");
    await panel.getByRole("button", { name: "リンクを追加" }).click();
    await panel.getByRole("link", { name: "仕様" }).waitFor();

    await panel.getByText("Docsへの書き出しとAI向けコンテキスト").click();
    await panel.getByRole("button", { name: "Docsに書き出す" }).click();
    await panel.getByText("概要・共通指示のDocs: 最新").waitFor();
    await panel.getByRole("button", { name: "標準コンテキスト" }).click();
    const contextBlock = panel.locator(".asset-text").filter({ hasText: '"level": "standard"' });
    await contextBlock.waitFor();
    const contextText = await contextBlock.textContent();
    assert.match(contextText, /設計まで完了/);
    assert.match(contextText, /Driveを使う/);

    // Recurring tasks for the selected project
    await page.getByText("繰り返しタスク", { exact: true }).click();
    await page.getByText("繰り返し設定はまだありません。").waitFor();
    const recurring = page.locator("details").filter({ has: page.getByText("繰り返しタスク", { exact: true }) });
    await recurring.getByLabel("タスク名").fill("週次の整理");
    await recurring.getByLabel("単位").selectOption("day");
    await recurring.getByRole("button", { name: "繰り返しを追加" }).click();
    await recurring.getByText(/1日ごと/).waitFor();
    await recurring.getByRole("button", { name: "今日までの分を作成" }).click();
    await page.getByText("今日までの分として 1件を作成しました。").waitFor();
    await recurring.getByRole("button", { name: "停止" }).click();
    await recurring.getByText(/停止中/).waitFor();

    // Time summary
    await page.getByText("作業時間の集計", { exact: true }).click();
    const summary = page.locator("details").filter({ has: page.getByText("作業時間の集計", { exact: true }) });
    await summary.getByLabel("集計単位").selectOption("project");
    await summary.getByRole("button", { name: "集計する" }).click();
    await summary.locator("tfoot").getByText("合計").waitFor();

    // Data integrity (owner)
    await page.getByText("データの整合性（管理者）").click();
    await page.getByText("未解決の競合はありません。").waitFor();
    await page.getByRole("button", { name: "確認する（書き込みなし）" }).click();
    await page.getByText(/行を確認 · 検出 0件/).waitFor();

    // State survives reload
    await page.reload();
    await page.getByRole("heading", { name: "タスク一覧", exact: true }).waitFor();
    await page.getByLabel("表示するプロジェクト").selectOption({ label: "共有テスト" });
    await page.locator("details.knowledge summary").first().click();
    await page.getByText("次の作業: 実装 / レビュー").waitFor();
    assert.deepEqual(errors, []);
    await context.close();
    console.log(`knowledge panels ok at ${width}px`);
  }
} finally {
  await browser.close();
}
