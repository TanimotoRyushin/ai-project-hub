# AI Project Hub

自分のPCで動かし、自分のGoogleスプレッドシートとDriveに保存するタスク管理アプリです。リポジトリの利用者がそれぞれ独立した環境を作ります。配布者が運営するサーバー、共通のユーザー台帳、Firebase、Cloud Runは不要です。Googleへの接続が必要なので、オフラインでは使えません。

Webではワークスペースの作成と、タスクの作成・検索・編集・完了・アーカイブ・復元ができます。「一覧」と「カンバン」を切り替え、未完了だけを絞り込んだり、カードをドラッグして状態を変更したりできます。スマートフォンやキーボードではカードの選択メニューから移動できます。RESTではプロジェクト、タグ、依存関係、カスタム項目、一括変更も扱えます。

一覧とカンバンでプロジェクトを作成し、表示対象を絞り込めます。「プロジェクト詳細」では目的・ゴール・使用技術・日程・共通指示を管理できます。新規タスクは選択中のプロジェクトに入ります。「すべてのプロジェクト」を選んでいる場合は未所属になります。一覧の「タスク詳細」で説明や子タスクの進捗を確認し、「編集」で所属を変更できます。

一覧の「編集」で親タスク、タグ、優先度、見積もりを設定できます。「タスク詳細」から作業日と分数を記録し、「日報・週報」で期間ごとの報告を作成・保存・編集できます。既存の9列のタスク一覧は[CSVから取り込み](docs/local.md#タスク一覧のcsv取り込み)できます。

ワークスペースの「ダッシュボードを開く」から、全体の完了率と状態別の件数を確認できます。「期限超過」「今日が期限」「進行中」を選ぶと、該当する未完了タスクに絞り込めます。タスク名を押すと説明が開き、編集権限があればその場で完了にできます。

![デモ環境でタスクの期限と全体の進捗を確認するダッシュボード](docs/images/dashboard.png)

![デモ環境で未着手・進行中・完了の3列にタスクを表示したカンバン](docs/images/kanban.png)

## 自分のPCで使う

Linux・macOS・WindowsのWSL2向けの手順です。Git、[uv](https://docs.astral.sh/uv/)、Python 3.12、Node.js 22とnpmを使います。WSL2ではLinux側のホームディレクトリにクローンしてください。

1. リポジトリを取得し、そのディレクトリを開きます。配布用のGitバンドルから取得する場合は `git clone ai-project-hub.bundle ai-project-hub` を実行し、`cd ai-project-hub` で移動します。
2. [Google側の準備](docs/local.md) に沿って、空のスプレッドシート1冊と自分専用のGoogle接続設定2ファイルを用意します。
3. 以下を順に実行します。初期設定でシートのURL、ユーザー名、パスワードを入力します。`.env` の作成やUUIDの手動発行は不要です。

```sh
./local build
./local setup
./local start
```

[http://localhost:3000](http://localhost:3000) でログインし、ワークスペースを作成します。「Google を接続」で自分のDriveを許可し、戻ったら「初期化を再開」を選びます。タスク用のスプレッドシートはワークスペースごとに自動作成されます。

| 操作 | コマンド |
| --- | --- |
| PC側の設定を診断 | 停止して `./local doctor` |
| 管理ブックの読み取りも診断 | 停止して `./local doctor --online` |
| 2回目以降の起動 | `./local start` |
| 終了 | 起動した端末で Ctrl+C |
| パスワードの再設定 | `./local password` |
| Claude Code用のMCPトークン作成 | `./local mcp`（[手順](docs/local.md#claude-codeから使うmcp)） |
| 更新後の再ビルド | 停止して `./local build` |

**他の人にはソースコードだけを渡してください。** `.secrets/`、`.env`、Google接続情報、管理ブックは共有しません。設定のバックアップと復旧は[ローカル運用ガイド](docs/local.md)にまとめています。Docker Composeや既存Firebase環境は[別構成の手順](docs/deployment.md)を参照してください。

## デモを起動

Docker Composeを使う場合は、`.env.example` を `.env` にコピーし、`docker compose up --build` を実行します。

Node 22とPython 3.12を直接使う場合は、2つのターミナルで起動します。

```sh
cd apps/backend
uv sync --frozen
APP_MODE=demo uv run --frozen uvicorn hub.main:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

```sh
cd apps/web
npm ci
APP_MODE=demo npm run dev -- --hostname 127.0.0.1
```

`http://localhost:3000` を開き、デモからワークスペースを作成して「Google を接続」を選択すると初期化が完了します。デモは合成データをプロセス内に保持し、再起動すると消去されます。

`apps/backend` の `uv run --frozen pytest` でバックエンドを検証できます。`apps/web` の `npm run typecheck` と `npm run build` でWebの型とビルドを確認します。

| 文書 | 内容 |
| --- | --- |
| [要件定義](docs/requirements.md) | スコープ、要件と受入条件、前提 |
| [アーキテクチャ](docs/architecture.md) | レイヤー、主要フロー、整合性 |
| [データベース](docs/database.md) | 全シートの定義、制約、初期化と移行 |
| [REST API](docs/api.md) | パス、契約、エラー、競合・冪等性 |
| [MCP](docs/mcp.md) | ツール契約、認可、クライアント互換性 |
| [セキュリティ](docs/security.md) | 認証、秘密情報、環境分離 |
| [画面設計](docs/ui.md) | 画面、モバイル導線、状態表示 |
| [テスト設計](docs/testing.md) | 自動テスト、公式資料調査、実機検証 |
| [デプロイ・運用](docs/deployment.md) | Docker Compose、Cloud Run、監視 |
| [実装計画](docs/roadmap.md) | Phase別のタスク、完了条件、未決事項 |

[既存のタスク一覧をCSVで検査・取り込みする手順](docs/local.md#タスク一覧のcsv取り込み)
