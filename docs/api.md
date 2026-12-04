# REST API v1（設計案）

FastAPIが `/api/v1` 以下に提供する。Pydanticを共通契約とし、OpenAPI JSONをCIで生成・差分検査する。以下では `W=/api/v1/workspaces/{workspace_id}`。プレースホルダーはUUID。フィールド名は[データ定義](database.md)と共通で、読み取り専用・管理用フィールドは入力から除外する。

Phase 1で実装済みのWeb経路は `auth/me`、ワークスペースの一覧・作成・詳細、OAuth開始とコールバック、初期化操作の照会と再開。作成の202には操作の `workspace_id` が含まれる。Ownerは `GET W/initialization` から初期化操作を再取得できるため、OAuthから戻った後やブラウザーを開き直した後も再開できる。デモのOAuth開始は即時成功し、実Google環境では認可URLを返す。初期一覧は所属する有効なワークスペースを返す。

## 共通契約

- 認証はFirebase ID tokenのBearer。パスワードログイン・再設定・OAuthコールバックは後述。認証後にWorkspace Membershipと操作権限を判定。Viewer=R、Member=R/W、Admin=R/W/A、Owner=R/W/A/O。本人の記録やDrive本文の権限は個別に検査する。
- `Create<T>` は業務上入力可能な必須フィールドと任意フィールド、`Patch<T>` は更新可能なフィールドの部分集合。未送信は維持、nullは任意項目のクリア。列の必須・型・既定値は[スキーマ](database.md)に従う。入力に未知項目を許容しない。単体は `{data:T}`、一覧は `{data:T[], next_cursor:string|null}`。単体には更新可能なレコードの `etag` を返す。
- リストは `limit`（初期25、上限100）、`cursor`。カーソルは主体・ワークスペース・条件と安定したソートキー（標準は作成日時とID、変更履歴は日時とID）に拘束する。スナップショット保証がないリストは同時更新によりページ間で変動しうる。日時区間は開始を含み終了を含まない。
- 更新は `If-Match` 必須。ETagはワークスペース・リソースと版・現行ハッシュに紐づく。外部変更を検出した場合は `409 conflict`、失効・条件無効の確認は `409 preview_stale`。欠落は `428 precondition_required`。
- 作成・アクション・ジョブ・確定操作には `Idempotency-Key` を使用。同じ主体・経路・ワークスペース・キーと入力で照合し、成功済みの結果を返す。入力が違えば409。タイムアウトによる再送は同一キー。キー記録と変更を可能な範囲で同一保存バッチに入れる。
- 共通成功は200。同期作成201、保全して非同期進行する操作202。400不正なカーソル・未対応操作、401認証、403権限、404不存在（所属外も共通応答）、409競合・依存違反、413ペイロード上限、415非対応MIME、422入力型・制約、428前提条件不足、429試行制限、503 Google API障害・照合待ち。429/503の再試行可能時には `Retry-After`。
- エラー形式は `{"error":{"code":"conflict","message":"更新を確認してください","request_id":"...","details":{"fields":["status_key"]}}}`。エラーにトークン、メールの存在、他ワークスペースの情報、上流生レスポンスを含めない。

## 認証・ワークスペース

| メソッドとパス | 入力 → 出力 | 権限 |
| --- | --- | --- |
| POST `/api/v1/auth/password` | `{username,password}` → `{custom_token}`。WebがFirebase SDKで交換しFirebaseセッションを開始 | 未認証・レート制限 |
| POST `/api/v1/auth/password-reset` | `{username}` → 202（通知結果の共通応答） | 未認証・レート制限 |
| GET `/api/v1/auth/me` | なし → `UserSummary` | 有効ユーザー |
| GET / POST `/api/v1/workspaces` | 一覧 / `Create<Workspace>` → `Workspace[]` / `Operation` | 有効ユーザー / 作成権限を持つ利用者 |
| GET / PATCH `W` | なし / `Patch<Workspace>` → `Workspace` | R / A、無効化はO |
| GET / PATCH `W/settings` | なし / `Patch<WorkspaceSettings>` → `WorkspaceSettings` | R / A |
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
| `W/tasks` | project_id, parent_id, status_key, priority_key, tag_ids, ready, due_from, due_to, q, archived → Task[] | POST Create<Task> W → Task（タグID、カスタム値を同送可）、GET 詳細 R、PATCH Patch<Task> W |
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

## アクションと集計

| パス・メソッド | 入力 → 結果 | 権限 |
| --- | --- | --- |
| POST `W/tasks/{id}/complete` | If-Match、空ボディ → Task | W |
| POST `W/tasks/bulk/preview` | `{task_ids,change}` → `{preview_token,expires_at,rows:[{id,etag,before,after}],errors}` | W |
| POST `W/tasks/bulk/commit` | `{preview_token}` → `{updated_ids,rejected}` | W |
| GET `W/projects/{id}/context` | `level=minimal/standard/detailed,cursor?,limit?,max_chars?` → `ProjectContext` | R |
| GET / PATCH `W/projects/{id}/instructions` | なし / `{instructions}` → `{instructions,etag}` | R / W |
| GET `W/time-entries/summary` | `start_date,end_date,project_id?,task_id?,group_by=day/week/month/project/task` → `{buckets:[{key,actual_minutes,estimate_minutes}],total_minutes}` | R |
| GET `W/reports/context` | `kind,start_date,project_id?` → `{start_date,end_date,completed,in_progress,work,actual_minutes,unresolved,next_actions,generated_at}` | R |
| GET / PUT `W/assets/{id}/content` | GET `offset?,limit?,range?,format?` → 型付きコンテンツまたはダウンロード。PUT multipart file、If-MatchとDrive版 → AssetまたはOperation | R / W、Drive権限 |
| POST `W/imports/preview` | `{source_file_id,sheet,header_row,mapping,value_maps,identity_columns}` → `{preview_token,fingerprint,counts,sample,row_errors}` | A、移行元ACL |
| POST `W/imports` | `{preview_token}` → Operation | A、移行元ACL |
| GET `W/imports/{id}` | なし → Operationと行結果、再開可否 | A |
| POST `W/imports/{id}/resume` | `{source_fingerprint}` → Operation。保存されたソース条件も再検証 | A、移行元ACL |

`BulkChange` はstatus、priority、due_date、タグ追加・削除、archiveまたはrestore。プレビューは副作用なし。確定時に主体・ワークスペース・操作内容・全対象ETag・期限を検査し、成功時に一括処理する。初期上限案は100件とし、1ブック内で一括検証してから1バッチで反映する。確認トークンは署名し、内容のハッシュと実行IDを持たせる。インポートの行結果はページングし、失敗済み行の再実行を操作IDで照合する。

`ProjectContext` は `{level,project,progress?,instructions?,decisions?,tasks?,assets?,latest_handoff?,changes?,next_cursor?,truncated}`。構成と上限は[MCP仕様](mcp.md)と共通。直接編集の変更日時は検出時点とし、実際の編集時刻を保証しない。
