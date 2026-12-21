# 実装計画

Phase 0の設計レビューとユーザー承認を経て、Phase 1のローカル実装と検証を実施した。デモ経路、Google API用アダプター、ユーザー名・パスワードと再設定を追加済み。2026年12月4日に専用Firebase・Google環境で初期化と再実行、実ファイルを照合し、Phase 1の基盤シナリオの受入を完了した。[検証記録](testing.md#phase-1のローカル検証)

2026年12月21日、Phase 2〜7のサービス・REST・MCP・Web画面を合成データで実装・検証した。Phase 4のMCPは設計表の全ツールをデモ用トークンで提供する。Phase 5はDriveの資料とDocsへの書き出し、Phase 6は繰り返しの生成ジョブとApps Script、Phase 7は整合性検査と競合の修復を含む。残る受入条件は実機確認で、ClaudeとClaude Codeの接続とGoogleモードのMCP認可方式（Phase 4）、実Google環境でのDocs変換・Drive ACL・ChatGPT Plus（Phase 5）、Apps Scriptのトリガー（Phase 6）、実際の業務シートでの外部編集試験と移行（Phase 7）。任意拡張のPhase 8は未着手。[検証記録](testing.md#phase-57の検証)

Phase 0 の成果物はこの文書を含む設計資料と開発ガイド。Phase 1開始にはユーザーの承認が必要。実装後の完了条件は各行に記載する。基盤の最初に環境とOAuth・Sheetsの技術検証を行い、承認が必要な判断に依存する機能は結果を確認してから実装を進める。

| Phase | 実装タスク | 完了条件 |
| --- | --- | --- |
| 0 設計 | 要件、アーキテクチャ、スキーマ、REST/MCP、認証、画面、テスト、デプロイ計画、公式仕様とローカル検証を記録 | 指示書の機能に設計の参照先があり、制約と要確認事項が見える。レビュー資料を提出 |
| 1 基盤 | Compose、Next.js、FastAPI、FastMCP、依存固定、Firebase、Google API、ワークスペース初期化、認可、保護と競合の最小検証 | テスト用Ownerが認証済みWebからWorkspaceを作成。Sheets/Drive/Docsを準備し、別WSアクセスを拒否。中断と再実行を確認 |
| 2 基本タスク | Project、Task、Service、検索、親子、依存、タグ、カスタム値、一括、アーカイブ | RESTと単体試験でCRUDから復元が成立。循環、越境、古い版、確認の失効を拒否 |
| 3 Web | ダッシュボード、一覧、カンバン、詳細、設定、モバイル、状態とエラー表示 | PCとスマートフォンで主要操作が完結。競合時の入力保持、キーボード操作をE2Eで確認 |
| 4 MCP | Streamable HTTPの認可、作業用ツール、クライアント接続 | Claude・Claude Codeで接続と操作を確認し、スコープやワークスペース権限で不許可操作を阻止 |
| 5 AI共有 | Driveアセット、Docs投影、指示、決定、引き継ぎ、リンク、変更、3段階コンテキスト | 別AIで同じコンテキストから再開。Drive ACL、上限、置換履歴、ChatGPT Plusの実機利用範囲を確認 |
| 6 業務効率 | 稼働時間、日報/週報、繰り返し、Apps Script | 集計が元記録に一致し、報告の保存/再取得と安全な定期生成・再実行が成立 |
| 7 データ連携 | Sheetsの差分・整合性と保全、インポート、復旧UI | 外部編集の試験条件・検出結果を文書化。不正値の隔離、合意した競合の修復、ドライラン、再実行、元シート無変更を確認 |
| 8 クラウド | Cloud Run、環境分離、GitHub Actions、コスト監視、権限解除とバックアップ復元 | テスト環境でデプロイ、改訂切替、モニタリング、停止・復旧を演習。運用コストと業務環境の適用条件を報告 |

## 認証の運用変更

各利用者のローカル運用を標準とする。独立した管理ブックの初期化、環境ID・所有者IDの自動生成、途中失敗からの再開、ループバック起動を追加した。Phase 8のクラウド展開は任意の拡張とし、ローカル利用の前提には含めない。

運用コストを優先し、新規構成は管理ブックでのパスワード認証に対応。既存のFirebase環境は選択可能とする。単一プロセスでの合成データ試験を実施。専用の実ブックでの初期化・再設定と保存先OAuthの再確認は未実施。複数インスタンスに展開する前にセッションと試行制限の共有方法、メモリとAPI割当を評価する。

## 依存バージョン候補

公式の安定リリースからの初期候補。ローカルで見つかったランタイムはNode 22.23.4とPython 3.12.3。配布物のビルドはそれぞれのサポート中パッチに揃え、下記の実際の依存解決と試験をもって採用する。

| 系統 | 安定候補 | 固定前に確認する点 |
| --- | --- | --- |
| Web | Node 22 LTS、Next.js 16.5.0、React 19系、TypeScript strict、Tailwind 4系、shadcn/uiのNext.js向け構成 | NextとReactのpeer dependencies、採用UIのビルド、対応ブラウザー。 [Next.js releases](https://github.com/vercel/next.js/releases/tag/v16.5.0) · [Next.js 16要件](https://nextjs.org/docs/app/guides/upgrading/version-16) · [shadcn/ui Tailwind v4](https://ui.shadcn.com/docs/tailwind-v4) |
| API | Python 3.12、FastAPI 0.165.1、FastMCP 4.2.6、Pydantic 2.14.4 | ASGI依存の解決、Pydantic型とOpenAPI、MCP lifespan、両MCPプロトコル版の疎通。 [FastAPI 0.165.1](https://github.com/fastapi/fastapi/releases/tag/0.165.1) · [FastMCP 4.2.6](https://github.com/PrefectHQ/fastmcp/releases/tag/v4.2.6) · [Pydantic 2.14.4](https://github.com/pydantic/pydantic/releases/tag/v2.14.4) |
| テスト | pytest 9.2.0、Vitest 5.1.2、Playwright 1.65.2 | Node/Python下限、Viteの制約、CIのブラウザー導入。 [pytest](https://github.com/pytest-dev/pytest/releases/tag/9.2.0) · [Vitest](https://github.com/vitest-dev/vitest/releases/tag/v5.1.2) · [Playwright](https://github.com/microsoft/playwright/releases/tag/v1.65.2) |

## レビューが必要な事項

| 判断・未確認事項 | 選択肢と影響 | 解消条件 |
| --- | --- | --- |
| 業務環境への外部AI、自作アプリ、OAuthの許可 | 組織ごとの許可・制限を確認する。個人環境から業務データへ接続する前提を置かない | 業務運用開始前にユーザーと組織が確認 |
| 既存タスク管理シート | 列や値、ヘッダー位置を仮定しない。移行時は匿名化した構造と権限を確認 | Phase 7でサンプルと移行先を確認 |
| 既存Driveファイル・シートの選択 | ファイル単位のPickerと短命トークン、またはサーバー専用トークンと追加読み取りスコープ。ブラウザー露出とOAuth審査のトレードオフ | Phase 1で個人テスト用ファイルで試験し、許容する方式を承認 |
| Google OAuth公開状態 | External Testingでは更新トークンの期限により定期処理が中断。Internal適格性、In production、検証例外、管理者許可を確認 | Phase 1で運用先ごとに確認 |
| ユーザー名認証とGoogle連携 | サーバーで名前をUIDに解決する案。資格情報を受け取る経路の防御と閉鎖登録下のプロバイダー連携を検証 | Phase 1で認証・未登録拒否・再設定試験 |
| MCP認可サーバーとクライアント | FastMCP OAuth Proxy＋既存IdP、または管理型認可サーバー。登録方式、永続状態、トークン失効、費用を比較 | Phase 1で方式の試験計画と候補決定、Phase 4でClaude/Claude Code実測 |
| Googleトークン永続化 | Secret Managerで接続単位、または環境単位の暗号化保存。個別失効、費用、復旧、同時更新の差 | Phase 1で方式承認、Phase 8で実費確認 |
| Sheetsの同時編集 | 保護した列と限定的な直接編集、ハッシュと差分・修復を基本案とする。取り逃しが許容できない列は変更申請用タブを経由する案 | Phase 1で試験、Phase 7で対象列と許容範囲を承認 |
| SheetsとDocsの正本 | Sheetsを正本としOverview・Instructionsを投影する案。Docsを編集の起点とする場合は、取り込みと競合の追加設計が必要 | Phase 5までに編集面を承認 |
| ChatGPT PlusのGoogle Drive操作 | 公式連携の本人環境で読取・書込・同期の可否を分けて確認。Web経由で標準操作が完結する設計 | Phase 5で実機確認 |
| GCPの実費 | Cloud Run、バックエンドの保存・認可、転送、ログとシークレットの実費を試験。0円は目標 | Phase 8で費用と許容条件を確認 |

## Phase 0 設計レビュー

初期OwnerがWebからワークスペースを作成し、保存先の認可を済ませて初期化を再開する経路を、Phase 1 の最初の縦断シナリオとする。正常系に加え、別ワークスペースの参照拒否と、Drive作成結果が不明な場合の再実行を確認する。

| 確認事項 | Phase 1で詰める内容 |
| --- | --- |
| 初期Ownerと管理ブック | ログイン直後のユーザー照合と初回作成は、ワークスペースのストレージ接続前に発生する。環境単位で管理ブックを読む資格情報と、既存のMembershipを持たない初期Ownerに作成権限を与える方法を決める。 [認証と初期登録](security.md) · [管理ブックの定義](database.md) |
| 作成とOAuthの順序 | 初回作成でワークスペース、Owner所属、操作を同じ管理ブックに保存する案を検証する。保留中でもOwnerがOAuthを開始できることと、認可後に同じ操作IDで再開できることを確かめる。 [REST契約](api.md#認証ワークスペース) · [保存・競合・復旧](architecture.md#保存競合復旧) |
| 開発環境 | このワークスペースで Node 22.23.4、Python 3.12.3、uv 0.13.10 を確認した。Docker CLIとComposeはWSL連携が無効のため起動確認ができなかった。依存解決とComposeの起動確認はPhase 1の初期検証に含める。 |
