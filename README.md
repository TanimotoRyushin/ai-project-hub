# AI Project Hub

Google Sheets と Google Drive を使い、プロジェクト、タスク、資料、AI間の引き継ぎを管理する個人向けWebアプリの設計です。PC・スマートフォンのWeb UIと、Claude・Claude Code向けのMCPを想定しています。

現在は **Phase 0（要件・詳細設計）** です。アプリの起動手順は基盤実装後に追加します。Phase 1 の開始にはユーザー承認が必要です。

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

作業開始時のワークスペース名は `task-app` で、Gitは有効なリポジトリとして認識しませんでした。公開時のリポジトリ名は `ai-project-hub` を予定しています。
