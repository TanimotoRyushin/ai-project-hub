# テスト設計・Phase 0 検証記録

## Phase 1のローカル検証

- pytest 9件で、未認証・越境・スコープ不足の拒否、同時作成時の冪等性、Drive応答喪失後の再開、曖昧な結果での作成保留、OAuth stateの一回性、型付きセル、保護設定のバッチを確認した。
- 合成データを使用し、FastMCPのStreamable HTTPを2025-11-25の `initialize` と2026-07-28の `server/discover` で確認した。テストでは認証済みMCPから予約したワークスペースをRESTで取得した。
- Next.jsの本番ビルドと型検査を実施し、Chromiumの1280px・390px幅でログイン、ワークスペース作成、デモ接続、初期化、リロード後の状態表示を確認した。
- Docker Composeの構文検証は通過。Docker DesktopのLinuxエンジンに接続できないため、イメージのビルドとCompose起動は未検証。Firebase・Google APIを使う受入試験は[テスト環境を用意した後に実施する](deployment.md#googleテスト環境)。

## 実装後のテスト

| 層 | 観点 | 合格条件 |
| --- | --- | --- |
| pytest 単体 | タスク・親子・循環・カスタム型・繰り返し・集計・認可・変換・競合 | ワークスペース外の参照、自己・間接循環、不正入力を拒否。閏年・月末、0件、日界、再実行、タイムアウト後の照合を検証 |
| pytest 結合 | REST、FastMCP、Sheets/Drive、Firebase、Apps Script | 共通サービス、役割の一致、OpenAPI、MCP型、型付き文字列書き込み、OAuth失効、Drive ACL、ジョブ署名・重複をテストダブルで確認 |
| Vitest | フォーム、一覧状態、フィルタ、一括、競合、再送 | 入力保持、エラー表示、確認前に変更しない、モバイル操作を確認 |
| Playwright | Google/ユーザー名ログイン、ワークスペース、プロジェクト、タスク、資料、引き継ぎ、時間、インポート、アーカイブ・復元 | 通常経路と権限不足・通信失敗・競合からの回復を、PCとスマートフォン相当の幅で確認 |
| セキュリティ | 未認証、越境、権限不足、資格情報露出、悪意ある資料テキスト | REST/MCPの不正操作を拒否。エラー、トレース、ビルド出力、リクエストログに秘密が出ない。資料の文字列で操作権限が変化しない |

通常CIは業務データと実外部APIを使用しない。偽リポジトリは成功だけでなく429、曖昧なタイムアウト、部分失敗、失効と他者編集を模擬する。実機確認は個人の専用テスト環境と架空データで実施し、結果とクライアントのバージョンを記録する。

## 公式資料で確認した範囲

- Firebaseの標準パスワード照合はメールアドレスベース。ユーザー名解決と上流UID照合、公開登録無効時のGoogleリンク、再設定はアプリの設計・実機検証対象。 [Firebase Password Auth](https://firebase.google.com/docs/auth/web/password-auth) · [Firebaseユーザー](https://firebase.google.com/docs/auth/users)
- Driveの `drive.file` はファイル単位。既存ファイル参照とインポートにはアプリへのファイル付与または追加スコープが必要。External Testingの更新トークン失効条件を確認した。 [Driveスコープ](https://developers.google.com/workspace/drive/api/guides/api-specific-auth) · [Google OAuth](https://developers.google.com/identity/protocols/oauth2)
- Sheetsのバッチは同じリクエスト内で原子的。共同編集が結果に作用する。Apps ScriptのトリガーはAPIの更新を網羅しない。 [Sheets batchUpdate](https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets/batchUpdate) · [Apps Scriptトリガー](https://developers.google.com/apps-script/guides/triggers/installable)
- Claude CodeにはHTTPとリモートOAuthの設定がある。Claudeのリモート接続にはAnthropic側からのHTTPS到達性が必要。個別の認可サーバー、クライアント登録方式、Planや管理設定の組み合わせは実機試験対象。 [Claude Code](https://code.claude.com/docs/en/mcp) · [Claude リモートMCP](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp) · [MCP認可](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization)

## 資格情報を使わない検証

Python 3.12で小さなモデルを作り、(1) 同一versionの外部編集でも内容ハッシュの差で検知、(2) 事前比較からアプリ書き込みまでに起きた同一セル編集は直後の再読込では復元できない、(3) 月次アンカー01-31から閏年02-29と03-31を生成し、同一対象日のUUIDを再現、(4) 同じローカル日の異なるUTC日への変換、を確認した。このモデルはGoogle API実機の動作を計測するものではない。

## 実機での確認手順

| 対象 | 試験と合格条件 | 実施時点 |
| --- | --- | --- |
| Googleログイン・Firebase | 登録停止のテストプロジェクトで未登録、事前登録Google、正しいパスワード、誤り、再設定、有効UID失効を確認。未知と既知で外部応答が揃い、アプリの別Originは拒否 | Phase 1 の初期ゲート |
| Google Storage OAuth | Hub作成Sheets/Drive/Docs CRUD、既存ファイルの選択と未付与ID、元ACL失効、テスト状態での更新失効と再認可。GoogleログインがGoogle Storage権限を与えないことを確認 | Phase 1 の初期ゲート |
| Remote MCP OAuth | 合成データで手順 `initialize → tools/list → 認可済み read/write → 失効後401`。PKCE、audience違い、最小スコープ、メタデータ、Origin、未登録主体を検査。ClaudeとClaude Codeの結果を別々に記録 | 方式選定用にPhase 1で小規模検証。Phase 4で本受入 |
| Sheets競合 | 手動編集とREST/MCPを同時に実行。別・同セル、行挿入、重複ID、式、429、タイムアウト、改訂重複を比較。検出できた競合が復旧できることと、取り逃しが起こる窓を記録 | Phase 1 で試験ブック、Phase 7 で回帰試験 |
| Apps Script | TZ、閏年、月末、トリガー失敗・再実行、割当、署名期限と鍵無効化。何度走っても1日1件 | Phase 6 |
| ChatGPT Plus | 個人テスト用Driveで検索、本文、対象形式、編集可否をUIから確かめる。実際の利用プラン/地域/ワークスペースを記録 | Phase 5 |
| GCP | コールドスタート、MCP到達、秘密情報更新、ログと費用、環境分離と解除、復旧手順 | Phase 8 |

2026-12-04時点で、実アカウント・外部サービス・AIクライアントを使う接続試験は未実施。シェルからPyPIを名前解決できなかったため、依存解決・インストール・FastAPI/FastMCP立ち上げ試験も未実施。次のフェーズでロックを作る前に互換テストを行う。
