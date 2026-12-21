# REST API v1（設計案）

FastAPIが `/api/v1` 以下に提供する。Pydanticを共通契約とし、OpenAPI JSONをCIで生成・差分検査する。以下では `W=/api/v1/workspaces/{workspace_id}`。プレースホルダーはUUID。フィールド名は[データ定義](database.md)と共通で、読み取り専用・管理用フィールドは入力から除外する。

Phase 1で実装済みのWeb経路は `auth/me`、ワークスペースの一覧・作成・詳細、OAuth開始とコールバック、初期化操作の照会と再開。作成の202には操作の `workspace_id` が含まれる。Ownerは `GET W/initialization` から初期化操作を再取得できるため、OAuthから戻った後やブラウザーを開き直した後も再開できる。デモのOAuth開始は即時成功し、実Google環境では認可URLを返す。初期一覧は所属する有効なワークスペースを返す。

Sheets認証では、ログイン成功時にHttpOnly CookieとCSRFトークンを発行する。ページ再読み込み時は `GET /api/v1/auth/session` でメモリ内のセッションからCSRFトークンを取り直す。本人の有効状態は `GET /api/v1/auth/me` など認証済みAPIで再検証する。認証済みAPIとログアウトにはCookieと `X-CSRF-Token` が必要。ログインおよび変更リクエストは `APP_BASE_URL` と一致するOriginを必須とする。再設定は管理者コマンドを使用する。

Firebase方式では `POST /api/v1/auth/password` と `POST /api/v1/auth/password-reset` をアプリのOriginから利用できる。照合には登録済みの内部ユーザーのFirebase UIDを使い、成功時はカスタムトークンを返す。再設定の受付は202 `{"accepted":true}`、試行制限は429と `Retry-After` を返す。

## 共通契約

- 認証はSheetsセッションまたはFirebase ID tokenのBearer。パスワードログイン・再設定・OAuthコールバックは後述。認証後にWorkspace Membershipと操作権限を判定。Viewer=R、Member=R/W、Admin=R/W/A、Owner=R/W/A/O。本人の記録やDrive本文の権限は個別に検査する。
- `Create<T>` は業務上入力可能な必須フィールドと任意フィールド、`Patch<T>` は更新可能なフィールドの部分集合。未送信は維持、nullは任意項目のクリア。列の必須・型・既定値は[スキーマ](database.md)に従う。入力に未知項目を許容しない。単体は `{data:T}`、一覧は `{data:T[], next_cursor:string|null}`。単体には更新可能なレコードの `etag` を返す。
- リストは `limit`（初期25、上限100）、`cursor`。カーソルは主体・ワークスペース・条件と安定したソートキー（標準は作成日時とID、変更履歴は日時とID）に拘束する。スナップショット保証がないリストは同時更新によりページ間で変動しうる。日時区間は開始を含み終了を含まない。
- 更新は `If-Match` 必須。ETagはワークスペース・リソースと版・現行ハッシュに紐づく。外部変更を検出した場合は `409 conflict`、失効・条件無効の確認は `409 preview_stale`。欠落は `428 precondition_required`。
- 作成・アクション・ジョブ・確定操作には `Idempotency-Key` を使用。同じ主体・経路・ワークスペース・キーと入力で照合し、成功済みの結果を返す。入力が違えば409。タイムアウトによる再送は同一キー。キー記録と変更を可能な範囲で同一保存バッチに入れる。
- 共通成功は200。同期作成201、保全して非同期進行する操作202。400不正なカーソル・未対応操作、401認証、403権限、404不存在（所属外も共通応答）、409競合・依存違反、413ペイロード上限、415非対応MIME、422入力型・制約、428前提条件不足、429試行制限、503 Google API障害・照合待ち。429/503の再試行可能時には `Retry-After`。
- エラー形式は `{"error":{"code":"conflict","message":"更新を確認してください","request_id":"...","details":{"fields":["status_key"]}}}`。エラーにトークン、メールの存在、他ワークスペースの情報、上流生レスポンスを含めない。

## 認証・ワークスペース

| メソッドとパス | 入力 → 出力 | 権限 |
| --- | --- | --- |
| POST `/api/v1/auth/password` | `{username,password}` → Sheetsは `{data:{csrf_token}}`、Firebaseは `{custom_token}` | 未認証・レート制限 |
| GET `/api/v1/auth/session` | Cookie → `{data:{csrf_token}}` | Sheetsセッション |
| POST `/api/v1/auth/logout` | 空 → `{data:{logged_out:true}}` | SheetsセッションとCSRF |
| POST `/api/v1/auth/password-reset`（Firebaseのみ） | `{username}` → 202（通知結果の共通応答） | 未認証・レート制限 |
| GET `/api/v1/auth/me` | なし → `UserSummary` | 有効ユーザー |
| GET / POST `/api/v1/workspaces` | 一覧 / `Create<Workspace>` → `Workspace[]` / `Operation` | 有効ユーザー / 作成権限を持つ利用者 |
| GET / PATCH `W` | なし / `Patch<Workspace>` → `Workspace` | R / A、無効化はO |
| GET / PATCH `W/settings` | なし / `Patch<WorkspaceSettings>` → `WorkspaceSettings` | R / A |
| GET `W/dashboard` | なし → `Dashboard` | R |
| POST `W/storage/oauth/start` | なし → `{authorization_url}` | O |
| GET `/api/v1/auth/storage/callback` | Googleから `code,state` またはエラー → アプリへの303 | 期限・一回性・開始主体・接続先に結び付くstateと認証済みセッション |
| POST `W/storage/disconnect` | `{etag}` → `Operation` | O |
| GET `W/operations/{id}` | なし → `{id,state,progress,result_refs,errors}` | 操作開始者またはA |
| POST `W/operations/{id}/resume` | `{}` → 同じ操作IDの `Operation` を再開 | 操作開始者またはA、元操作の現行権限も必要 |
| POST `/api/v1/internal/jobs/{kind}` | `{workspace_id,run_id,target_date?}` → `Operation`。kindはrecurrenceまたはreconcile | ワークスペースとジョブ種別に限定した資格情報 |

## 業務リソース

コレクション `C` の詳細パスは特記がなければ `C/{id}`。一覧条件は共通カーソルと下表の項目。条件に含まれないアーカイブは通常一覧から除外する。

| コレクション | 一覧 GET の条件と内容 | 書き込みと詳細 |
| --- | --- | --- |
| `W/projects` | status, q, archived → Project[] | POST Create<Project> W → Operation、GET 詳細 R、PATCH Patch<Project> W |
| `W/tasks` | project_id, parent_id, status_key, priority_key, tag_ids, ready, completed, due_from, due_to, q, archived → Task[] | POST Create<Task> W → Task（タグID、カスタム値を同送可）、GET 詳細 R、PATCH Patch<Task> W |
| `W/task-dependencies` | task_id, direction → Dependency[] | POST `{prerequisite_id,successor_id}` W → Dependency、DELETE 詳細 W → 論理解除済みDependency |
| `W/tags` | q, archived → Tag[] | POST Create<Tag> W、PATCH Patch<Tag> W → Tag |
| `W/custom-fields` | type, archived → CustomField[] | POST Create<CustomField> A、PATCH Patch<CustomField> A → CustomField |
| `W/recurring-tasks` | enabled → RecurringTask[] | POST Create<RecurringTask> W、GET詳細 R、PATCH Patch<RecurringTask> W。enabled=falseで停止 |
| `W/time-entries` | start_date, end_date, project_id, task_id, user_id → TimeEntry[] | POST Create<TimeEntry> W、PATCH Patch<TimeEntry> 本人/A → TimeEntry |
| `W/reports` | kind, project_id, start_date, end_date → Report[] | POST Create<Report> W、GET詳細 R、PATCH Patch<Report> 作者/A → Report |
| `W/assets` | project_id, q, availability → Asset[] | POST JSON `{project_id,drive_file_id,label}` で参照登録、またはmultipart `project_id,label,file` で作成。W → AssetまたはOperation。GET詳細 R、PATCH label等 W |
| `W/decisions` | project_id必須、status → Decision[] | POST Create<Decision> W → Decision。採択・置換は `supersedes_id` と旧版etagを検証 |
| `W/handoffs` | project_id必須 → Handoff[]（新しい順） | POST Create<Handoff> W → Handoff |
| `W/external-links` | project_id必須 → ExternalLink[] | POST Create<ExternalLink> W、PATCH Patch<ExternalLink> W → ExternalLink |
| `W/activity-logs` | since, project_id, entity_type, action → ActivityLog[] | GETのみ。R向け差分は表示権限に従って省略。Aに復旧用の範囲を許可 |
| `W/sync-conflicts` | status, entity_type → Conflict[] | GET詳細 A、POST 詳細 `/resolve` A に `{choice,patch?,expected_current_hash}` → Conflict |

GET一覧は原則R、SyncConflictsはA。Taskの応答には `child_progress` と `ready`、Workspacesの一覧には現在のRoleを含める。作成者や所有者は認証情報から決める。

### Phase 2で実装済みのプロジェクトとタスク操作

初期化済みのワークスペースで `POST/GET W/projects`、`POST/GET W/tasks` と、それぞれの詳細のGET・PATCHを利用できる。作成は `Idempotency-Key`、更新は `If-Match` を使用する。プロジェクトの作成は201で、応答の `data.result_refs.project_id` が作成した行のIDになる。Sheetsへの登録完了時点で操作はreadyとなり、Docs投影はpendingとなる。タスクの作成は201でタスクを返す。状態・優先度を省略するとManagementのSettingsから既定値を選ぶ。

タスク一覧は `q`、`project_id`、`parent_id`、`status_key`、`priority_key`、`tag_ids`、`ready`、`completed`、`due_from`、`due_to` に対応する。期限は YYYY-MM-DD で片側だけでも指定でき、両端の日付を含む。期限条件を指定すると期限未設定のタスクを除外する。開始日が終了日より後なら422、期限条件を変えて前のカーソルを使うと400を返す。プロジェクト一覧は `q` と `status` に対応する。両方ともアーカイブの絞り込みとページングを利用できる。タスクは `status_key` を完了状態に更新すると完了日時を記録する。親タスク詳細の `child_progress` はアーカイブされていない直接の子の件数と完了件数を返す。

### ダッシュボード

`GET W/dashboard` は所属と初期化状態を確認し、ワークスペースの `Tasks` と `Settings` をまとめて読み取る。`data` は次の内容を持つ。

- `today` はワークスペースの `timezone` での集計日（YYYY-MM-DD）。`settings` は `GET W/settings` と同じ表示設定。
- `total`、`completed`、`status_counts` はアーカイブを除いた全件数、完了日時がある件数、状態キー別の件数。親子は各1件として数える。該当なしの状態は辞書から省略する。
- `overdue` は期限が集計日より前、`due_today` は集計日と同日、`in_progress` は状態キーが `in_progress` の件数。いずれも未完了のみを数える。進行中のタスクは期限条件にも該当しうる。
- `open_tasks` は未完了の全件を含む。各要素は `id`、`title`、`status_key`、`priority_key`、`due_date` と、該当する分類（`overdue`、`today`、`in_progress`）を格納した `groups`。期限の昇順（未設定は末尾）、優先度の `order` の降順、タイトル、IDの順に並ぶ。詳細と更新用のETagは `GET W/tasks/{id}` で取得する。

### カンバンと一覧の表示設定

初期化済みのワークスペースで `GET W/settings` を利用できる。Viewerを含む所属メンバーに `{data:{statuses,priorities}}` を返す。両配列の各要素は `key`、`label`、`color`（#と6桁の16進数）、`order`、`default` を含み、状態には `completed` も含む。各配列は `order` の昇順。重複キー、不正な色、既定値の不足・重複などは409。ほかの設定や管理用の列は返さない。設定のPATCHは未実装。

カードの移動は `PATCH W/tasks/{id}` に `If-Match` と `{"status_key":"in_progress"}` のような移動先のキーだけを送る。完了日時も通常のタスク更新と同じルールで保存する。

### タスクの完了と取り消し

一覧の `completed=true` は完了日時があるタスク、`completed=false` は未完了のタスクを返す。未指定は両方を含む。着手可否の `ready` とは独立し、先行タスク待ちも未完了に含む。

`POST W/tasks/{id}/complete` はSettingsの `completed=true` の状態に切り替え、サーバーで完了日時を記録する。`POST W/tasks/{id}/reopen` は `default=true` かつ `completed=false` の状態に戻し、完了日時を解除する。変更先の候補が一意でない場合、アーカイブ済みの場合、既に指定した完了状態の場合は409。元の進捗状態に戻したい場合はPATCHで明示的に `status_key` を指定する。

両操作とも `If-Match` と `Idempotency-Key` を指定し、本文は空にする。必須ヘッダー不足は428、古いETagは409。タスクと操作履歴を同一バッチで保存する。同じ主体・ワークスペース・タスク・操作で同じキーとETagを再送すると、初回の結果を返し再更新しない。キーを変えずにETagを変更すると409。

### カスタム項目とタスクの値

OwnerとAdminは `POST W/custom-fields` で項目を作成し、`PATCH W/custom-fields/{id}` で更新できる。所属メンバーは `GET W/custom-fields` から定義とETagを取得できる。一覧は `type`、`archived`、ページングに対応する。SelectとMultiSelectの `options` は `[{"key":"review","label":"レビュー"}]` の形式で指定する。キーは項目内で一意。使用中の型や選択キーを変えると409になる。必須に切り替えるには、アーカイブされていない全タスクに有効な値が必要。

タスクの `custom_values` は項目IDをキーとするオブジェクト。PATCHは指定したキーだけ更新し、nullで値を解除する。Textの空文字とMultiSelectの空配列も解除を表す。Numberの0とCheckboxのfalseは値として保存する。Dateは `YYYY-MM-DD`、URLはユーザー情報を含まないHTTPまたはHTTPS、Selectは選択キー、MultiSelectは重複のないキー配列を受け付ける。アーカイブした項目は既存の値を保持し、編集する場合は先に項目を復元する。タスクと値、対応する操作履歴はSheetsの同一バッチで保存する。

### タスクへのタグ付け

タスクの作成・更新時に `tag_ids` でタグIDの配列を指定する。PATCHで省略すると従来の割り当てを維持し、空配列はすべての割り当てを解除する。追加できるのは同じワークスペース内の使用中のタグ。タスクの詳細・一覧の `tag_ids` はID順で、アーカイブしたタグへの既存の参照も含む。複数のタグで一覧を絞り込むには `?tag_ids=<id1>&tag_ids=<id2>` と指定する。指定したタグをすべて持つタスクが対象となる。

タスク、タグとの対応行、操作履歴をManagementの同一バッチで保存する。解除した対応行はアーカイブし、同じタグを再度割り当てると元のIDを復元する。

### タスクの依存関係

`POST W/task-dependencies` に先行タスクの `prerequisite_id` と後続タスクの `successor_id` を送る。どちらも同じワークスペース内の使用中のタスクに限る。同じ関係の重複、自己参照、間接的な循環は409。未完了の先行タスクがある後続タスクは `ready=false` になる。

`GET W/task-dependencies` は有効な関係を返す。`task_id` と `direction=incoming|outgoing|both` で絞り込める。`DELETE W/task-dependencies/{id}` は `If-Match` で版を確認して論理解除する。解除済みの組を新しい作成キーで追加すると、元の関係IDを復元する。

### Phase 2で実装済みのタグ操作

初期化済みのワークスペースで `GET/POST W/tags` と `GET/PATCH W/tags/{id}` を利用できる。名前は前後空白を除去し、Unicode NFKCと大文字小文字を正規化した値で一意性を検査する。作成には `Idempotency-Key`、更新には直前の応答の `data.etag` をそのまま `If-Match` に指定する。`archived_at` にタイムゾーン付き日時を送るとアーカイブし、nullで復元する。通常一覧は使用中のタグを、`archived=true` はアーカイブ済みのタグを返す。Googleモードはタグと変更履歴をManagementの同一バッチで保存する。

## アクションと集計

| パス・メソッド | 入力 → 結果 | 権限 |
| --- | --- | --- |
| POST `W/tasks/{id}/complete` | If-Match、Idempotency-Key、空ボディ → Task | W |
| POST `W/tasks/{id}/reopen` | If-Match、Idempotency-Key、空ボディ → Task | W |
| POST `W/tasks/bulk/preview` | `{task_ids,change}` → `{preview_token,expires_at,rows:[{id,etag,before,after}],errors}` | W |
| POST `W/tasks/bulk/commit` | `{preview_token}` → `{updated_ids,rejected}` | W |
| GET `W/projects/{id}/context` | `level=minimal/standard/detailed,cursor?,limit?,max_chars?` → `ProjectContext` | R |
| GET / PATCH `W/projects/{id}/instructions` | なし / `{instructions}` → `{instructions,etag}` | R / W |
| GET `W/time-entries/summary` | `start_date,end_date,project_id?,task_id?,group_by=day/week/month/project/task` → `{buckets:[{key,actual_minutes,estimate_minutes}],total_minutes}` | R |
| GET `W/reports/context` | `kind,start_date,project_id?` → `{start_date,end_date,completed,in_progress,work,actual_minutes,unresolved,next_actions,projects:[{project_id,name,items:[{title,state}]}],draft,generated_at}`（`draft` はプロジェクト別の報告本文） | R |
| GET / PUT `W/assets/{id}/content` | GET `offset?,limit?,range?,format?` → 型付きコンテンツまたはダウンロード。PUT multipart file、If-MatchとDrive版 → AssetまたはOperation | R / W、Drive権限 |
| POST `W/imports/preview` | `{source_file_id,sheet,header_row,mapping,value_maps,identity_columns}` → `{preview_token,fingerprint,counts,sample,row_errors}` | A、移行元ACL |
| POST `W/imports` | `{preview_token}` → Operation | A、移行元ACL |
| GET `W/imports/{id}` | なし → Operationと行結果、再開可否 | A |
| POST `W/imports/{id}/resume` | `{source_fingerprint}` → Operation。保存されたソース条件も再検証 | A、移行元ACL |

`BulkChange` はstatus、priority、due_date、タグ追加・削除、archiveまたはrestore。プレビューは副作用なし。確定時に主体・ワークスペース・操作内容・全対象ETag・期限を検査し、成功時に一括処理する。上限は100件で、1ブック内で一括検証してから1バッチで反映する。確認トークンは署名し、内容のハッシュと実行IDを持たせる。インポートの行結果はページングし、失敗済み行の再実行を操作IDで照合する。

実装済みのRESTではプレビューと確定の両方に `Idempotency-Key` を送る。例えばプレビューの入力は次の形式になる。

```json
{"task_ids":["00000000-0000-4000-8000-000000000001"],"change":{"priority_key":"high","due_date":null}}
```

`change` は `status_key`、`priority_key`、`due_date`、`add_tag_ids`、`remove_tag_ids`、`archived` を組み合わせて指定できる。日付のnullは期限の解除、`archived:false` は復元を表す。応答の `data.rows` はタスクごとに変更される項目の前後値を返す。対象ごとの検証エラーがあれば `errors` に理由を返し、確定トークンは発行しない。プレビューは10分間有効で、ローカルAPIの再起動時には再取得が必要。

確定時は `{"preview_token":"…"}` を送る。失効時は409 `preview_stale`。新しいキーでプレビューを取り直す。確定の応答を受け取れなかった場合は元のトークンと確定時のキーで再送すると、保存済みの結果が返る。プレビューで差分のなかったタスクは `updated_ids` に含まれない。

`ProjectContext` は `{level,project,progress?,instructions?,decisions?,tasks?,assets?,latest_handoff?,changes?,next_cursor?,truncated}`。構成と上限は[MCP仕様](mcp.md)と共通。直接編集の変更日時は検出時点とし、実際の編集時刻を保証しない。

## ローカル版で実装済みの集計・移行API

- `GET W/task-options` は使用中の親候補のIDとタイトル、タグをまとめて返す。
- Ownerは `POST W/tasks/import/preview` にUTF-8 CSVの内容をJSON文字列で送り、行の内容と同一行の出現回数に基づくキーからタスクへの辞書を取得する。書き込みは行わない。`POST W/tasks/import` はその辞書を1〜50件ずつ受け取る。行別キーで再送を判定し、タスクと履歴を同じバッチに保存して `created` と `skipped` を返す。完了日は現地正午に変換する。
- `POST W/time-entries` は `task_id,work_date,minutes,description` を受け取る。分数は1〜1440で、利用者は認証情報から決める。
- `GET W/reports/context?kind=daily&start_date=YYYY-MM-DD` は指定日から1日または7日（weekly）の集計を返す。終了日を含めない。次の予定は期間終了日以降に期限がある未完了タスクの先頭10件。集計はワークスペース単位。
- `POST W/reports` は `kind,start_date,title,body,counts_hash` を受け取り集計を照合する。変更時は409。作業時間と報告の登録は書き込み権限と `Idempotency-Key` が必要。`PATCH W/reports/{id}` はタイトルと本文を受け取り、作成者または管理者の書き込み権限と `If-Match` を検証する。
- `GET W/reports` と `GET W/time-entries` は使用中の記録を25件ずつ返す。次ページは `cursor` で指定する。設計表のプロジェクト単位の集計と作業時間の更新は未対応。

## Phase 5〜7で実装済みのAPI

いずれも初期化済みのワークスペースが対象。作成は `Idempotency-Key`、更新は `If-Match` を使う。応答の形式とエラーは共通契約と同じ。

- **共通指示**: `GET/PATCH W/projects/{id}/instructions` は `{project_id,instructions,etag}`。プロジェクトのETagを共有する。
- **プロジェクトのDriveフォルダ**: プロジェクト作成時に `<workspace>/projects/<プロジェクト名>/{assets,documents}` を作り、IDを `folder_id`、`assets_folder_id`、`documents_folder_id` に保存する。フォルダは `appProperties` の目印で検索してから作るため重複しない。Driveに失敗してもプロジェクトは保存され、定期実行（`./local start` では1時間ごと）か次のDocs書き出し・資料作成で作り直す。名前を変更するとフォルダ名も変わる。Hubで作成した資料は `assets` に置く。
- **Docsへの書き出し**: `POST W/projects/{id}/projection` は概要と共通指示をプロジェクトのDriveフォルダにGoogle Docとして作成または更新し（フォルダ導入前にワークスペース直下へ作ったDocは移動する）、`overview_doc_id`、`instructions_doc_id`、`projection_status=ready` を保存したプロジェクトを返す。Docは `appProperties` の目印で検索してから作るため、応答を失った後に再実行してもDocは増えない。書き出し対象の項目を変更すると `projection_status` は `pending` に戻る。Docsは参照用で、編集の正本はSheets。
- **コンテキスト**: `GET W/projects/{id}/context?level=minimal|standard|detailed&limit=1..50&max_chars=500..16000`。本文の合計文字数とJSON 64KiBの上限を超える分は省略し、`truncated` と一覧ごとの `omitted` 件数を返す。続きは各一覧APIで取得する。`notice` は本文を参照データとして扱う旨の固定文。
- **決定**: `GET W/decisions?project_id=&status=`、`POST W/decisions`。`supersedes_id` と `superseded_etag` を指定すると、採択中の旧決定を同じバッチで `superseded` にする。`PATCH W/decisions/{id}` は提案中の決定を `{status:"accepted"|"rejected"}` にする。
- **引き継ぎ**: `GET W/handoffs?project_id=`（新しい順）、`POST W/handoffs`。`task_ids`・`asset_ids`・`decision_ids` は同じプロジェクトのものに限る。保存してもタスクの状態は変わらない。
- **外部リンク**: `GET/POST W/external-links`、`PATCH W/external-links/{id}`。URLはユーザー情報を含まないHTTP/HTTPSに限り、保存時に取得しない。
- **変更履歴**: `GET W/activity-logs?since=&project_id=&entity_type=&action=`。`since` はタイムゾーン付き。OwnerとAdminにだけ `before`・`after` を返す。
- **資料**: `GET W/assets?project_id=&q=&availability=&archived=`、`POST W/assets` は `{project_id,drive_file_id,label}` で既存ファイルの参照登録、`{project_id,label,text}` でUTF-8テキストをDriveに作成。`PATCH W/assets/{id}` は `label`・`archived_at`、Hub作成の資料だけ `text` と `drive_revision` で本文を更新する（版が違えば409）。`GET W/assets/{id}/content?offset=&limit=` は本文の一部と `next_offset`、`trust:"untrusted_data"` を返す。対応形式はテキスト、Markdown、CSV、JSON、Google Docs（テキストに変換）、Google Sheets（CSVに変換）。その他は415、アクセスできないファイルは403 `drive_access_denied`。資料作成は同期処理で、Operationではなく資料を返す。
- **繰り返し**: `GET/POST W/recurring-tasks`、`GET/PATCH W/recurring-tasks/{id}`。`template` は `title,description,project_id,status_key,priority_key,estimate_minutes,due_offset_days`。`POST W/recurring-tasks/generate?target_date=` は今日（ワークスペースの日付）までの分を作る。タスクIDは設定IDと発生日から決まるため、同じ日の分は再実行しても1件。停止中の設定は対象外。取りこぼしの補完は最大62日。
- **作業時間**: `GET W/time-entries` は `start_date`・`end_date`（終了日を含まない）・`project_id`・`task_id`・`user_id` で絞り込め、各記録にタスクの `project_id` を付ける。`PATCH W/time-entries/{id}` は本人またはAdmin以上。`GET W/time-entries/summary` は `group_by=day|week|month|project|task`。期間は366日まで。見積もりはプロジェクト・タスク単位の集計でのみ、タスクごとに1回数える。
- **報告**: `GET W/reports` は `kind`・`start_date`・`end_date` で絞り込め、`context` を展開して返す。`GET W/reports/{id}` で詳細を取得する。
- **整合性**: `POST W/reconcile?dry_run=true|false`（Admin以上）は全タブを読み、直接編集（`stale_write`）、ID重複、参照切れ、不正な日付・状態・優先度・見積もりを検出する。`dry_run=true` は書き込まない。`false` は未記録の検出だけを `SyncConflicts` に追記する。同じ行の同じ状態は1件にまとめる。`GET W/sync-conflicts?status=open|resolved&entity_type=`、`GET W/sync-conflicts/{id}`（`baseline`・`live`・`current_hash` を含む）、`POST W/sync-conflicts/{id}/resolve` は `{choice:"accept_current"|"restore_baseline"|"dismiss",expected_current_hash,patch?}`。修復後の行も同じ検査を通らなければ422で書き込まない。行が変わっていれば409 `preview_stale`。ID重複や行の削除はSheetsで直してから `dismiss` する。
- **ジョブ**: `POST /api/v1/internal/jobs/recurrence|reconcile` は `JOB_SECRET_FILE` を設定したときだけ有効。本文 `{workspace_id,run_id,target_date?}` を、ワークスペースとジョブ種別から派生した鍵でHMAC-SHA256署名し、`X-Hub-Timestamp`（Unix秒、前後5分）と `X-Hub-Signature` に付ける。同じ `run_id` の再送は初回の結果を返す。
