import assert from "node:assert/strict";
import { chromium } from "playwright";

const origin = "http://127.0.0.1:3218";
const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 390, height: 820 } });
  page.setDefaultTimeout(15000);
  await page.goto(origin);
  const username = page.getByLabel("ユーザー名");
  await username.waitFor();
  assert.equal(await page.getByText("Google でログイン").count(), 0);
  await username.fill("Owner");
  await page.getByLabel("パスワード", { exact: true }).fill("synthetic-test-password");
  await page.getByRole("button", { name: "ログイン", exact: true }).click();
  await page.getByLabel("名前", { exact: true }).fill("Sheets test");
  await page.getByRole("button", { name: "作成", exact: true }).click();
  const workspace = page.getByRole("heading", { name: "Sheets test" });
  await workspace.waitFor();
  await page.reload();
  await workspace.waitFor();
  await page.getByRole("button", { name: "Google を接続", exact: true }).click();
  await page.getByRole("link", { name: "タスク一覧を開く" }).click();
  await page.getByLabel("タイトル", { exact: true }).fill("動作確認");
  await page.getByRole("button", { name: "作成", exact: true }).click();
  await page.getByRole("heading", { name: "動作確認" }).waitFor();
  await page.getByRole("button", { name: "ダッシュボード", exact: true }).click();
  await page.getByText("1件中 0件完了").waitFor();
  await page.reload();
  await page.getByRole("button", { name: /動作確認/ }).click();
  await page.getByRole("button", { name: "完了にする" }).click();
  await page.getByText("すべてのタスクが完了しました。").waitFor();
  await page.getByText("1件中 1件完了").waitFor();
  await page.getByRole("link", { name: /ワークスペース一覧/ }).click();
  // A ready workspace must still allow its owner to renew Google consent.
  await page.route("**/storage/oauth/start", route => route.fulfill({
    json: { data: { authorization_url: origin + "/?storage=connected" } },
  }));
  await page.reload();
  await page.getByRole("button", { name: "Google を再接続" }).first().click();
  await page.getByText(/Google 接続が完了しました/).waitFor();
  await page.getByRole("button", { name: "ログアウト" }).click();
  await username.waitFor();
  await page.reload();
  await username.waitFor();
  console.log("Sheets login, workspace creation, dashboard, reload and logout passed");
} finally {
  await browser.close();
}
