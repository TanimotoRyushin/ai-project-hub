# Sheets スキーマ v1（設計案）

シート名と列名は固定する。見出しは1行目。列宣言は `名前:型` が必須、`?` が任意、`=値` が初期値。任意欄の初期値は空。必須で初期値のない値は作成時に指定するかサービスが採番する。

| 型 | 表現・検証 |
| --- | --- |
| ID | UUID文字列。通常v4、繰り返し・インポートの決定的なIDはv5。Firebase UIDとGoogleのIDはtext |
| text / enum | 文字列。前後空白を正規化する項目を型で定義。enumは指定値または設定の安定キー |
| datetime / date | UTCのRFC 3339 / `YYYY-MM-DD`。文字列として保存。表示時にローカルTZへ変換 |
| int / number / bool | Sheetsの数値・真偽値セル。intは整数、numberは有限値 |
| JSON | UTF-8のJSON文字列。項目ごとに定めた配列・オブジェクト型のみ許可。空欄とJSON nullを区別 |
| URL / color | http/https URL（ユーザー情報禁止）/ `#RRGGBB` |
| ref | 当該シートまたは指定のシステムシートのID。ワークスペースの相違や存在しない参照はエラー |

システムシート共通行および下表の各WSシートに、`id:ID`（主キー）、`created_at:datetime`、`updated_at:datetime`、`version:int=1`、`content_hash:text` を付ける。ハッシュは正規化済みの可変業務値から計算し、システム列を除外する。ActivityLogs、SystemLogsは追記専用。ワークスペースはブック単位で帰属するため各行にworkspace_idを重ねて持たない。複数項目の一意制約はアプリ側で検証する。ビジネス上の削除は `archived_at`、無効、または終了状態で表す。

## System Management（環境ごとに1冊）

| シート | 固有カラム | 制約・参照 |
| --- | --- | --- |
| Users | `firebase_uid?:text, username?:text, display_name:text, mcp_identities:JSON=[], active:bool=true` | UID・正規化済みユーザー名は環境内一意。MCPのissuer・subjectのペアも環境内一意で、管理者が事前登録する。Sheets認証ではusername必須でFirebase UIDは不要 |
| PasswordCredentials | `user_id:ref, password_hash:text` | Sheets認証専用の拡張タブ。Users.idと1対1。ハッシュ形式は `scrypt-v1$<salt hex>$<digest hex>`。v1基本スキーマのチェックサム対象外とし、別途見出しを検査 |
| Workspaces | `name:text, icon:text=folder, theme_color:color=#475569, timezone:text, management_sheet_id?:text, drive_folder_id?:text, instructions:text="", enabled:bool=true, provisioning:enum=pending` | IANA TZ。readyで2つのGoogle ID必須、環境内で各ID一意。provisioningはpending/ready/needs_repair |
| Memberships | `workspace_id:ref, user_id:ref, role:enum=owner, active:bool=true` | Workspaces・Usersを参照。ペア一意。有効なOwnerを最低1件保持 |
| StorageConnections | `workspace_id:ref, user_id:ref, google_sub:text, account_label:text, credential_ref:text, scopes:JSON, status:enum=pending, authorized_at?:datetime` | Workspaces・Users参照。初期はワークスペース当たり1有効接続。statusはpending/active/revoked/reauth_required。credential_refは秘密ストアの不透明参照 |
| SystemSettings | `key:text, value:JSON` | key一意。環境IDなど非秘密の設定のみ |
| SchemaVersions | `scope:enum, workspace_id?:ref, schema_version:int, status:enum, operation_id:ID, checksum:text, applied_at?:datetime` | scopeはsystem/workspace。後者はworkspace_id必須。scope・workspace_id・バージョンで一意。statusはpending/applied/failed |
| SystemLogs | `operation_id:ID, actor_id?:ref, workspace_id?:ref, event:text, state:enum, payload_hash?:text, result:JSON={}` | stateはpending/applied/needs_repair/failed。操作IDに対するイベントを追記。機密を除いた作成済みリソースID・復旧状態を保持 |

## Workspace Management（ワークスペースごとに1冊）

| シート | 固有カラム | 制約・参照 |
| --- | --- | --- |
| Projects | `name:text, summary:text="", background:text="", purpose:text="", goals:JSON=[], tech_stack:JSON=[], status:enum=active, start_date?:date, target_end_date?:date, instructions:text="", folder_id?:text, overview_doc_id?:text, instructions_doc_id?:text, assets_folder_id?:text, documents_folder_id?:text, projected_version?:int, projection_status:enum=pending, archived_at?:datetime` | 日程順序。statusはplanned/active/completed/paused、projection_statusはpending/ready/needs_repair |
| Tasks | `title:text, description:text="", project_id?:ref, parent_id?:ref, status_key:text, priority_key:text, due_date?:date, estimate_minutes?:int, completed_at?:datetime, archived_at?:datetime, recurring_id?:ref, occurrence_date?:date, import_key?:text` | Projects・Tasks・RecurringTasks参照。estimate≧0。status/priority既定値はSettings。完了状態はcompleted_atと一致。recurring_idと日付はペアで一意。import_key一意 |
| TaskDependencies | `prerequisite_id:ref, successor_id:ref, archived_at?:datetime` | Tasks参照。ペア一意、自己参照・循環不可 |
| Tags | `name:text, color:color=#475569, archived_at?:datetime` | 正規化名はワークスペースで一意。既存参照を残す |
| TaskTags | `task_id:ref, tag_id:ref, archived_at?:datetime` | Tasks・Tags参照。ペア一意。再追加時に復元 |
| CustomFields | `name:text, type:enum, options:JSON=[], required:bool=false, archived_at?:datetime` | 型はText/Number/Date/Select/MultiSelect/Checkbox/URL。選択肢は安定キーと表示名。利用中のキー・型の変更には移行が必要 |
| CustomValues | `task_id:ref, field_id:ref, value:JSON, archived_at?:datetime` | Tasks・CustomFields参照。ペア一意。型に応じ文字列・有限数・日付・選択キー・キー配列・真偽値・URL。空値はレコードをアーカイブする。必須項目定義の有効化前に既存値を検査 |
| RecurringTasks | `name:text, template:JSON, unit:enum, interval:int=1, weekdays:JSON=[], anchor_date:date, end_date?:date, enabled:bool=true, last_evaluated_date?:date` | unitはday/week/month、間隔≧1。曜日指定は週ルールでISO曜日1–7。templateはタスク作成可能項目と相対期限。終了日を含む |
| TimeEntries | `task_id:ref, user_id:ref, work_date:date, minutes:int, description:text="", archived_at?:datetime` | TasksとシステムUsers参照。分数>0。登録時のPrincipalを帰属に使う |
| Reports | `kind:enum, start_date:date, end_date:date, project_id?:ref, author_id:ref, title:text, body:text, context:JSON, generated_at:datetime, archived_at?:datetime` | daily/weekly。endは排他。Projects・Users参照。本文編集と生成時の集計値を分ける |
| Assets | `drive_file_id:text, project_id:ref, label:text, source:enum, mime_type?:text, last_known_revision?:text, availability:enum=pending, archived_at?:datetime` | Projects参照。プロジェクトとDrive IDのペア一意。sourceはmanaged/reference。availabilityはpending/available/inaccessible/removed |
| Decisions | `project_id:ref, title:text, background:text, decision:text, rationale:text, alternatives:JSON=[], impact:text="", status:enum=proposed, supersedes_id?:ref, author_id:ref` | Projects・Decisions・Users参照。proposed/accepted/rejected/superseded。置換関係は同一プロジェクトで循環なし。採択時に旧版を同時更新 |
| Handoffs | `project_id:ref, summary:text, completed:JSON=[], in_progress:JSON=[], unresolved:JSON=[], next_actions:JSON=[], task_ids:JSON=[], asset_ids:JSON=[], decision_ids:JSON=[], source:text, author_id:ref` | Projects・Users参照。関連IDは同一プロジェクト内。本文とタスク状態は独立 |
| ExternalLinks | `project_id:ref, title:text, url:URL, archived_at?:datetime` | Projects参照。URL取得は行わない |
| ActivityLogs | `operation_id:ID, actor_id?:ref, source:enum, entity_type:text, entity_id?:ID, project_id?:ref, action:text, before?:JSON, after?:JSON, request_hash?:text, result_refs?:JSON` | rest/mcp/job/sheets。Sheetsの編集者が不明ならactor空。実行記録・同期チェックポイントは同じブックに追記。機密を除外 |
| Settings | `key:text, value:JSON` | key一意。status/priorityの安定キー、名称、色、並び順、既定値、完了フラグ。初期案は todo/in_progress/done と low/normal/high。参照中のキーは廃止扱いにして履歴を残す |
| SyncConflicts | `operation_id:ID, entity_type:text, entity_id?:ID, observed_at:datetime, reason:enum, baseline?:JSON, current?:JSON, status:enum=open, resolution?:JSON, resolved_by?:ref, resolved_at?:datetime` | reasonはduplicate_id/invalid_value/broken_reference/stale_write/ambiguous_write/structure_changed。statusはopen/resolved。保全対象の業務値はOwner/Adminに限定 |

## 初期化・スキーマ移行

1. `initialize_system.py` で管理者用ブック、見出し、保護、SchemaVersionsを初期化。有効な既存スキーマは再利用し、未知バージョンは運用者へ報告する。
2. `initialize_workspace.py` で接続とGoogle IDを確認し、ブック・フォルダ・全17シート・初期設定を作る。SystemLogsの操作IDで再開する。
3. `validate_data.py` で見出し、ID、型、一意制約、参照、循環、数式を検査する。直接編集用の範囲は、提案ではタスクの名前・説明・有効な状態・優先度・期限・見積もりに限定する。ID、参照、ハッシュ、完了日時、設定と監査列は保護する。日付はプレーンテキスト書式＋形式チェック。編集対象のセルに入力規則を設定する。
4. 移行時は手動編集と通常書き込みを止め、アクセス制限されたコピー、ドライラン、スキーマ移行、件数と参照の照合の順で実施する。各段階をSchemaVersions/SystemLogsに記録し、失敗時は再開またはコピーから復元する。`migrate_tasks.py` は既存業務シートからのインポート用で、スキーマ更新と区別する。
5. API書き込みは文字列セルを型指定する。直接編集は `userEnteredValue` を取得し、式・重複や範囲変更を検証する。式やCSV出力の危険な先頭記号を値として安全に扱う。基準値や差分を保存する範囲は情報種別と[セキュリティ設計](security.md)に従う。
