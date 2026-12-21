# MCP仕様（設計案）

FastMCPをFastAPIにマウントして `/mcp` で Streamable HTTP を提供する。MCP側のlifespanを親アプリに統合する。初期はステートレスのリクエスト処理を候補にし、通信形式やプロトコルバージョンを実機で確認する。 [FastMCP HTTP deployment](https://gofastmcp.com/docs/deployment/http) · [MCP Transport](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports)

Phase 1のローカルデモは `APP_MODE=demo` と `DEMO_MCP_TOKEN` の両方を設定したときに有効になる。Bearerで渡したデモ用トークン（`hub.read`・`hub.write`・`hub.admin`）を検証し、RESTと同じサービスを `apps/backend/hub/mcp_tools.py` から呼ぶ。ワークスペース、ダッシュボード、プロジェクト、タスク、子タスク、完了・取り消し、一括変更・アーカイブ・復元、依存、タグ、カスタム項目、作業時間、日報・週報のツールを提供する。Phase 5・6のツールは後述。ローカル運用（`./local start`）では、`./local mcp` で作る個人用トークンを設定すると、同じツールをループバックの `/mcp` で提供し、操作者はインストールのOwnerとする。Ownerは呼び出しごとに管理ブックで有効性を確認する。外部公開するGoogleモードのMCPは、認可サーバーの選定と接続検証後とする。

実装上の補足: 状態変更は `complete_task`・`reopen_task` に分け、いずれも `etag` と `idempotency_key` を受け取る。一括系は `task_ids` だけで呼ぶとプレビューを返して書き込まず、`preview_token` と新しい冪等キーで呼んだときに確定する。両方の指定は `invalid_input`。エラー本文は `{error:{code,message,request_id,details?}}` のJSON文字列を `isError:true` のテキストとして返す。

## 入出力と認可

全ワークスペース内ツールはUUIDの `workspace_id` 必須。`list_workspaces` は認証主体の所属一覧、`create_workspace` は環境内に新規作成するため例外。プロジェクトやタスクの指定は `project_id`・`task_id` のように明示する。環境は接続したMCPサーバーで決まる。

成功は型付き `structuredContent` の `{data,...}`。一覧は `next_cursor` を付ける。入力・出力のフィールド型は[REST共通契約](api.md)と[データ定義](database.md)を参照。更新には表に記載がなくても `etag`、作成・書き込みには `idempotency_key` を入力する。WはMember以上と `hub.write`、AはAdmin以上と `hub.admin`、RはViewer以上と `hub.read`。個別所有者の検査はRESTと同じ。ワークスペース作成は環境で許可したユーザーと `hub.admin` が必要。

未認証・無効トークンの通信はHTTP 401と `WWW-Authenticate`。スコープ不足は検証したMCP仕様に沿って扱う。ツール実行エラーは `isError:true` と `{error:{code,message,request_id,details?}}`。全ツールにスキーマ・権限・所属・件数制約があり、`forbidden / not_found / invalid_input / retry_later` を共有する。変更系は `conflict / precondition_required`、確認系は `preview_stale / confirmation_required`、Driveは `drive_access_denied / unsupported_media` を追加する。

下表の例は共通引数を省いたJSONの項目例。`P/T/A/D` などは実際のIDに置換する。読み取りは状態を変更しない。書き込みの再送は同じ冪等キーで照合し、異なる入力への使い回しは競合となる。

| ツール | 権限 | 固有入力 → 出力 | 動作・例 |
| --- | --- | --- | --- |
| list_workspaces | 認証＋read | cursor?,limit? → WorkspaceSummary[] | 所属だけ一覧。例 `{limit:10}` |
| get_workspace_context | R | なし → WorkspaceSettings、role、instructions | 利用環境と設定確認。例 `{workspace_id:W}` |
| create_workspace | 環境作成権限 | Create<Workspace> → Operation | 作成予約、Google接続はWebで完了。例 `{name:"個人",timezone:"Asia/Tokyo"}` |
| list_projects | R | ProjectFilters?, cursor?,limit? → Project[] | 例 `{status:"active"}` |
| get_project | R | project_id → Project | 例 `{project_id:P}` |
| create_project | W | Create<Project> → Operation | Sheets登録とDrive準備。例 `{name:"開発"}` |
| update_project | W | project_id,patch → Project | 項目変更と投影予約。例 `{project_id:P,patch:{name:"開発A"}}` |
| get_project_context | R | project_id,level?,limit?,cursor?,max_chars? → ProjectContext | 例 `{project_id:P,level:"standard"}` |
| list_tasks | R | TaskFilters?,cursor?,limit? → Task[] | 例 `{project_id:P,ready:true}` |
| get_task | R | task_id → Task | 例 `{task_id:T}` |
| create_task | W | Create<Task>,tag_ids?,custom_values? → Task | 例 `{title:"回帰テスト",project_id:P}` |
| update_task | W | task_id,patch → Task | 例 `{task_id:T,patch:{due_date:"2026-12-15"}}` |
| complete_task | W | task_id → Task | 完了日時を記録。例 `{task_id:T}` |
| bulk_update_tasks | W | task_ids,change → BulkPreview / preview_token → BulkResult | 確認前は書き込みなし。例 `{task_ids:[T],change:{priority_key:"high"}}` |
| archive_tasks | W | task_ids → BulkPreview / preview_token → BulkResult | 論理アーカイブ。例 `{task_ids:[T]}` |
| restore_tasks | W | task_ids → BulkPreview / preview_token → BulkResult | 整合性検証後に復元。例 `{task_ids:[T]}` |
| create_subtask | W | parent_id,Create<Task>（所属は親から継承）→ Task | 例 `{parent_id:T,title:"表示確認"}` |
| add_dependency | W | prerequisite_id,successor_id → Dependency | 循環を検査。例 `{prerequisite_id:T,successor_id:U}` |
| remove_dependency | W | dependency_id → Dependency | 論理解除。例 `{dependency_id:D}` |
| list_tags | R | q?,cursor?,limit? → Tag[] | 例 `{q:"検証"}` |
| create_tag | W | Create<Tag> → Tag | 例 `{name:"検証",color:"#3B82F6"}` |
| list_custom_fields | R | type?,cursor?,limit? → CustomField[] | 例 `{type:"Checkbox"}` |
| create_custom_field | A | Create<CustomField> → CustomField | 例 `{name:"レビュー済",type:"Checkbox"}` |
| list_recurring_tasks | R | enabled?,cursor?,limit? → RecurringTask[] | 例 `{enabled:true}` |
| create_recurring_task | W | Create<RecurringTask> → RecurringTask | ルールを保存。例 `{name:"整理",unit:"week",weekdays:[1],anchor_date:"2026-12-07",template:{title:"整理"}}` |
| update_recurring_task | W | recurring_id,patch → RecurringTask | 未来の生成に反映。例 `{recurring_id:R,patch:{interval:2}}` |
| disable_recurring_task | W | recurring_id → RecurringTask | 以降の生成を停止。例 `{recurring_id:R}` |
| log_time | W | Create<TimeEntry> → TimeEntry | 本人の記録。例 `{task_id:T,work_date:"2026-12-04",minutes:30}` |
| update_time_entry | W・本人/A | entry_id,patch → TimeEntry | 例 `{entry_id:E,patch:{minutes:45}}` |
| list_time_entries | R | TimeEntryFilters?,cursor?,limit? → TimeEntry[] | 例 `{task_id:T,start_date:"2026-12-01"}` |
| get_time_summary | R | 日付範囲、group_by、project_id?,task_id? → TimeSummary | 例 `{start_date:"2026-12-01",end_date:"2027-01-01",group_by:"project"}` |
| get_report_context | R | kind,start_date,project_id? → ReportContext | 例 `{kind:"weekly",start_date:"2026-11-30"}` |
| save_report | W・更新は作者/A | Create<Report> または report_id,patch → Report | 例 `{report_id:R,patch:{body:"今週の進捗"}}` |
| list_reports | R | ReportFilters?,cursor?,limit? → Report[] | 例 `{kind:"daily"}` |
| list_assets | R | project_id?,q?,availability?,cursor?,limit? → Asset[] | 例 `{project_id:P}` |
| read_asset | R＋Drive ACL | asset_id,offset?,limit?,range?,format? → AssetContent | 上限付き。例 `{asset_id:A,limit:1000}` |
| register_asset | W＋Drive ACL | project_id,drive_file_id,label → Asset | 参照登録。例 `{project_id:P,drive_file_id:"driveId",label:"仕様書"}` |
| create_asset | W＋Drive ACL | project_id,label,text → Operation | UTF-8テキストをDriveに作成。例 `{project_id:P,label:"設計",text:"構成案"}` |
| update_asset | W＋Drive ACL | asset_id,label? または text と drive_revision → Asset/Operation | Hub管理テキストのみ本文変更。例 `{asset_id:A,label:"仕様書 v2"}` |
| get_project_instructions | R | project_id → Instructions | 例 `{project_id:P}` |
| update_project_instructions | W | project_id,instructions → Instructions | Docs投影を予約。例 `{project_id:P,instructions:"変更時はテストを実行する"}` |
| list_decisions | R | project_id,status?,cursor?,limit? → Decision[] | 例 `{project_id:P,status:"accepted"}` |
| save_decision | W | Create<Decision>,superseded_etag? → Decision | 置換を履歴化。例 `{project_id:P,title:"保管先",background:"共通化",decision:"Driveを使う",rationale:"利用中のため"}` |
| list_handoffs | R | project_id,cursor?,limit? → Handoff[] | 例 `{project_id:P,limit:5}` |
| get_latest_handoff | R | project_id → Handoff または null | 例 `{project_id:P}` |
| save_handoff | W | Create<Handoff> → Handoff | タスク状態から独立。例 `{project_id:P,source:"claude-code",summary:"設計完了",next_actions:["実装レビュー"]}` |
| list_external_links | R | project_id,cursor?,limit? → ExternalLink[] | 例 `{project_id:P}` |
| save_external_link | W | Create<ExternalLink> または link_id,patch → ExternalLink | 保存時にリンク先の取得を行わない。例 `{project_id:P,title:"資料",url:"https://example.org/docs"}` |
| get_changes | R | since,project_id?,entity_type?,cursor?,limit? → ActivityLog[] | UTCのsince以降。例 `{project_id:P,since:"2026-12-01T00:00:00Z"}` |

## プロジェクトコンテキスト

- minimalは概要・進捗・最新引き継ぎ。standard（既定）はこれに共通指示・有効な決定・進行中のタスク・資料メタデータを加える。detailedは他の関連タスク・詳細・外部リンク・変更履歴を加える。
- 設計上の初期上限はコンテキスト全体のUTF-8 JSON 64 KiB、本文フィールド合計16,000文字、既定25件・最大50件。実効上限を返し、省略は `truncated` とカーソル・資料IDで示す。最低限の概要と再取得情報が収まるよう自由文の抜粋を制限する。
- 資料本文は個別取得し、出典・取得範囲・信頼区分を返す。添付の指示とHubの共通指示を別フィールドに保持し、いずれもクライアントの権限やシステム指示を変更しない。
- 一括操作はプレビューと反映を分ける。クライアントの確認UIだけに依存せず、承認済みのWeb画面から得た短命確認を検証する案とする。初期に外部公開・物理削除のツールは提供しない。ツールの有効化はPhaseごとに行い、入力・出力スキーマと `tools/list` の大きさを計測する。

## 接続の設計と検証

Phase 1の第一候補はFastMCP OAuth Proxyと専用Google OIDCクライアントの組み合わせ。MCPの認可用クライアントを設け、`issuer + subject` の事前登録でHubユーザーに対応付ける。固定の署名鍵と認可状態の永続ストアを用意でき、運用者が失効を確認できる場合に採用する。既存の組織認可サーバーでクライアント登録とMCP向けaudienceを利用できる環境では、その直接利用も比較する。 [FastMCP OAuth Proxy](https://gofastmcp.com/docs/servers/auth/oauth-proxy) · [MCP認可仕様](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)

専用実機では、認可メタデータ取得、PKCE付き認可、クライアント登録、`tools/list`、許可された読取、権限外の書込、再起動後のセッション、失効後の401の順に確認する。別audience、未登録subject、許可外Originでも拒否を確認する。ClaudeとClaude Codeの接続実測と公開可否はPhase 4で確認する。

Remote MCPはHTTPS、OAuthの保護リソースメタデータ、認可サーバーメタデータ、PKCE、リソース向けaudience、スコープ、失効を検証する。2026-07-28 と互換対象の2025-11-25をレビューし、クライアントが実際に使う登録方式を測る。CIMD、事前登録、旧クライアント用DCRの必要性を接続試験で確認する。FirebaseログインやDriveのトークンをMCPアクセストークンとして転用しない。認可サーバー方式の選定は[未決事項](roadmap.md#レビューが必要な事項)として扱う。 [MCP 2026-07-28 認可](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) · [MCP 2025-11-25 認可](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)

Claude CodeはHTTPの公開またはローカル試験先、ClaudeのカスタムコネクタはAnthropic側から到達可能なHTTPS 443で検証する。Plan・管理設定・OAuth接続・読み取り・限定書き込み・失効をそれぞれ記録する。ChatGPT PlusはGoogle Drive公式連携を利用してテスト資料の読み取り・書き込みの可否と対象形式を確認する。独自MCPやDrive書き込みを機能要件の前提に置かず、操作はWebで完結できるようにする。 [Claude Code MCP](https://code.claude.com/docs/en/mcp) · [Claudeカスタムコネクタ](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp) · [ChatGPTのGoogle Drive連携](https://help.openai.com/en/articles/10929079-google-drive-app-and-setup-in-chatgpt)

デモ用MCPでは `get_dashboard` と `get_report_context` がRESTと共通のサービスからダッシュボードと期間集計を読み取る。Google接続環境のMCPは引き続き無効。

## Phase 5・6で追加したツール

`get_project_context`、`get_project_instructions`、`update_project_instructions`、`list_decisions`、`save_decision`、`list_handoffs`、`get_latest_handoff`、`save_handoff`、`list_external_links`、`save_external_link`、`get_changes`、`list_assets`、`read_asset`、`register_asset`、`create_asset`、`update_asset`、`list_recurring_tasks`、`create_recurring_task`、`update_recurring_task`、`disable_recurring_task`、`update_time_entry`、`get_time_summary` を追加した。`list_time_entries` と `list_reports` は絞り込みに対応した。設計表の全ツールを提供する。Docsへの書き出しと整合性の修復はWeb画面の操作とし、MCPには公開しない。
