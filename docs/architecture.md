# アーキテクチャ

モジュラーモノリス。Webとバックエンドを別プロセスとし、バックエンドのREST・MCPは同じアプリにマウントする。`apps/backend` 内のサービス・ドメイン・ポートと、アダプターの境界を維持する。

```mermaid
flowchart LR
  Web[Next.js Web] --> REST[FastAPI REST]
  AI[Claude / Claude Code] --> MCP[FastMCP Streamable HTTP]
  GAS[Google Apps Script] --> Jobs[内部ジョブAPI]
  REST --> Services[Application Services]
  MCP --> Services
  Jobs --> Services
  Services --> Domain[ドメイン規則]
  Services --> Repos[リポジトリ・接続ポート]
  Repos --> Sheets[(Google Sheets)]
  Repos --> Drive[(Google Drive / Docs)]
  Repos --> Secrets[環境別の秘密情報]
```

## レイヤーと運用境界

| 場所 | 責務 |
| --- | --- |
| `apps/web` | 認証UI、ワークスペース切り替え、RESTクライアント、取得・編集の画面状態 |
| `apps/backend/api`, `mcp`, `auth` | 認証情報からPrincipalを作る、Pydanticで入出力検証、HTTP/MCPエラー変換 |
| `apps/backend/services`, `domain` | ユースケースと認可、データの整合性、確認・再実行・監査。Web・MCP・ジョブで共有 |
| `apps/backend/repositories`, `adapters`, `sync`, `config` | UUIDによる読み書き、Google APIと秘密情報、外部変更の検知、起動時の設定検証 |
| `scripts`, `integrations/apps-script`, `infrastructure` | 初期化・移行・検証、スケジュール、DockerとGCP。内部ジョブは同じサービスに委譲 |

Principalは実行環境、内部ユーザーID、認証経路、MCPスコープまたはジョブ権限を持つ。公開経路はすべて対象IDでMembershipを確認してから接続を解決する。UUIDの所属を親・子・依存・タグ・資料ごとに検証する。環境を切り替えるランチャーは許可したURLのみを表示し、別環境にトークンやワークスペース情報を渡さない。

Phase 1では環境の管理ブックに、ワークスペース、Owner所属、初期化操作を原子的に予約する。予約処理は操作IDから導いた一意のSheetsメタデータIDを同じバッチに含める。初期Ownerの作成権限は環境設定の内部ユーザーIDで付与する。初期化はDriveフォルダ、Managementブック、シートと初期設定の順に進め、作成結果が不明な場合は操作IDで照合する。

## データとDrive

システム管理スプレッドシートにユーザー、所属、接続設定を置く。ワークスペースごとにManagementを用意し、業務データを保存する。フォルダは `AI Project Hub/<workspace>/{Management,projects/<project>/{Overview,Instructions,assets,documents}}`。識別と参照はファイルIDを使い、名前は表示用とする。

OverviewとInstructionsの構造化テキストはProjectsが正本。Google DocsはSheetsから生成する読み取り用の投影案とする。投影の結果・最終バージョンを記録し、失敗時に再生成する。Docsからの直接修正は上書き前の差分通知対象。ユーザーが反映を選ぶ場合は、内容をアプリでレビューし、Projectsを条件付き更新する。

| 形式 | 取得 | アプリからの更新 |
| --- | --- | --- |
| Hub作成のOverview / Instructions | Sheetsの構造化項目。DriveにはDocs投影 | Projects経由で投影 |
| 既存Docs | 権限がある場合にテキストエクスポート | 参照登録・ラベル等のアセット情報 |
| 既存Sheets | 範囲指定がある場合にセル値を取得 | アセット情報。Managementの更新はタスク等の専用操作 |
| 既存Slides | PDFなど許可した形式のエクスポート | アセット情報 |
| テキスト | UTF-8の範囲読み取り | Hub管理のファイル本文を更新。外部参照はアセット情報 |
| PDF・画像 | MIMEとサイズを検査してダウンロード。AIの一覧からはメタデータを返す | Hub管理のアップロードファイルのみ条件付き置換。外部参照はアセット情報 |

実ファイルを読取・更新するたびDrive権限を検査する。表示は `available / inaccessible / removed / pending` を区別し、取得できないファイルのキャッシュ本文を返さない。Workspace OAuthで操作する初期Owner運用では、接続アカウントへ委任した本人だけが外部資料を取得できる。複数ユーザー運用では、利用者ごとのGoogle権限を確認できるまで他メンバーへの本文共有を有効化しない。Driveの共有権限を自動変更しない。エクスポートの対応形式・制約は公式仕様を参照。 [Driveのファイル取得とエクスポート](https://developers.google.com/workspace/drive/api/guides/manage-downloads)

## 保存・競合・復旧

1. 読み取り時にUUID、参照、型と現行ハッシュを確認する。Listには検証済みの行を返す。異常行や変更処理中の行は隔離し、矛盾が影響する更新は止める。
2. 提案構成はバックエンド1インスタンス・1ワーカー。ワークスペースごとのロックでREST・MCP・ジョブを直列化。変更時に最新行・ハッシュ・依存を再取得し、期待値と違えば409を返す。行番号は直前の範囲指定に限る。API以外での行移動を防ぐため、フィルタビューで並び替え、物理的な行挿入・削除や行ソートは管理者メンテナンスに限定する。
3. 1ファイル内のデータと記録を型付き `spreadsheets.batchUpdate` にまとめ、文字列は `stringValue` で保存する。書き込み結果が不明なときは実行ID・UUIDで照合する。適用状態が未確定なら書き込みを保留し、結果確認を優先する。
4. 書き込み後に対象IDと変更項目を再読込する。差分検査も定期実行し、前回の検証済みスナップショットのハッシュと比較する。Apps ScriptのonEditを使う場合も再読込を促す通知に限定する。検出した有効な変更はアプリ側メタデータを更新して `sheets` 起因のActivityLogに記録。不正・不明の変更はSyncConflictsに退避する。
5. 上書きされた中間値や編集者を取り逃がす窓がある。Sheetsの原子的バッチは条件付き書き込みを提供せず、Cloud Runの改訂切替やSheets UIの編集をロックできない。書き込みワーカーの多重稼働は運用で避け、実測を基に直接編集範囲を承認する。復旧は現行値と保全値の比較、手動選択、再検証、監査の順で行う。 [Sheets batchUpdate](https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets/batchUpdate) · [Apps Scriptのトリガー制約](https://developers.google.com/apps-script/guides/triggers/installable)
6. Sheetsをまたぐ作成・Drive生成は `pending → ready / needs_repair`。システムの操作記録に確定済みリソースIDを段階保存する。APIが許せば事前割当IDを用い、それ以外は環境ID・操作IDのメタデータで照合する。検索結果と応答が曖昧な場合は再作成前に管理者が照合する。中断時には作成済みリソースを追跡し、復旧と再開を提供する。

202を返す処理では、応答前に操作指示と進捗を永続化し、処理できるステップをリクエスト内で実行する。途中経過は操作照会で表示。続きは操作再開APIまたは許可済みの定期ジョブが実行する。Cloud Runのレスポンス送信後にバックグラウンド処理が継続することを前提としない。

## 業務ルール

- 子は親と同一ワークスペース・同一プロジェクト。進捗はアーカイブを除く直属の子の完了数÷総数。子がいないときは未算出。親の状態は自動完了させない。プロジェクト移動で親子関係を破る操作、完了していない前提を残した完了操作を拒否する。
- 依存は前提から後続への有向辺。両者とも同一ワークスペース。着手可能は有効なタスクかつ未完の前提がない場合。未完の前提を参照中はアーカイブ前に関係の解消を求める。親子と依存の循環は各グラフで検証し、計算が相互依存しないようにする。
- 繰り返しはローカル日付基準。日・週・月と正の間隔、週の曜日集合、有効期間を保持。月末は元の日番号を保持して当月末に丸め、翌月は元の番号で計算する。生成済みタスクはルールの再編集・無効化でも維持する。生成IDはルールIDと対象日からUUIDv5で導出。同一バッチで生成と進捗を記録し、失敗は小さな範囲で再実行する。
- 時間集計は `work_date`、期間は開始日を含み終了日を含まない。週始まりは月曜を提案する。見積もりはタスクごとに1回加算し、稼働分数の合計と比較する。完了履歴はイベントの計測期間、進行中は取得時点の状態を用いる。報告書は期間、生成日時と内容をスナップショットとして保存する。
- インポートは入力元の権限を実行時にも確認する。ヘッダー・マッピング・値変換・自然キーまたはソースの安定IDを選び、正規化して重複を検査。プレビューと確定時でソース指紋・行指紋が一致することを確認する。移行先バックアップ方法を実行前に表示する。行IDと実行記録を同じ宛先バッチに書き、小分けに再開・照合する。安定IDがない場合はスナップショット単位で再試行を保証し、変更後の再取り込みは別の重複確認を要求する。
