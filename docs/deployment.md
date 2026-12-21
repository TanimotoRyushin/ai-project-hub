# デプロイと運用（案）

標準は[各利用者のPCと専用の管理ブックを使う構成](local.md)。この文書はDocker Compose、手動設定、既存Firebase環境、将来のクラウド展開を扱う。

## ローカルデモ

[README](../README.md#デモを起動) の手順で起動する。Webは3000、APIは8000を既定とし、Composeのホスト側公開はループバックに束縛する。APIの `/health/live` と `/health/ready` は起動後の外部APIを呼び出さない。

## Sheets認証

新規構成では `.env.example` の `AUTH_PROVIDER=sheets` を使う。実ストレージには `APP_MODE=google` が必要。デモでは認証方式の指定を無視する。WebとAPIで同じ設定を使う。

1. 専用のGoogle CloudプロジェクトでSheets・Drive・Docs APIを有効にする。環境ごとに非公開の管理ブックを用意し、サーバーのADC主体に編集権限を付与する。管理ブックの閲覧者・編集者とバックアップ先は信頼する運用管理者に限定する。一般利用者が共有する業務ブックと分ける。
2. `.env` に `APP_ENV_ID`、`APP_BASE_URL`、`SYSTEM_SPREADSHEET_ID`、`WORKSPACE_CREATOR_IDS`（初期OwnerのUUID）を指定する。管理ブックのADCと保存先用のWeb OAuthクライアントJSONを環境専用の除外ディレクトリに0600で置き、コンテナ内のパスを `GOOGLE_APPLICATION_CREDENTIALS` と `GOOGLE_OAUTH_CLIENT_CONFIG_FILE` に指定する。リダイレクトURIは `${APP_BASE_URL}/api/v1/auth/storage/callback`。Firebaseの設定欄は空でよい。
3. 以下の `OWNER_UUID` を登録したUUIDに、`owner` をユーザー名に置き換える。ユーザー名は英小文字、数字、ハイフン、アンダースコアの3〜32文字。管理コマンドは同時実行せず、実行中は管理ブックの直接編集を止める。

```sh
docker compose build backend
docker compose run --rm backend python -m scripts.initialize_system --owner-id OWNER_UUID --username owner
docker compose run --rm backend python -m scripts.set_password --user-id OWNER_UUID --username owner
docker compose up --build
```

パスワードは端末で15〜4096文字を2回入力する。引数、環境変数、シートには入力しない。初期化を再実行してもパスワードは変わらない。設定前のアカウントではログインできない。再設定は本人確認後に管理者が同じ `set_password` を実行する。登録済みの他の利用者にも各自の内部UUIDとユーザー名で実行する。変更結果が不明な場合は同じ操作で新しいソルト付きハッシュに更新できる。稼働停止にはUsersのactiveをFALSEにする。

既存Firebase環境の切り替えでは、管理ブックのアクセス権を確認してから同じ環境ID、管理ブック、内部UUID、ユーザー名で上記を実行する。`--owner-uid` は指定しない。既存のUIDと所属は保持される。Firebaseのパスワードは移行されず、Firebaseでのアカウント無効化もSheets認証には反映されない。切り替え前にUsersの有効状態を点検する。旧方式を使う場合は両プロセスで `AUTH_PROVIDER=firebase` を指定する。方式未指定の既存構成ではFirebaseプロジェクト設定があればFirebaseを使う。

セッションはAPIの単一プロセスに保持し、再起動すると再ログインが必要。ログインと認証済みリクエストの本人確認にはそれぞれ管理ブックの一括読み取りを1回使う。ログイン履歴やセッションの書き込みは発生しない。業務処理の読み書きは別途発生する。[Sheets APIの利用制限と料金](https://developers.google.com/workspace/sheets/api/limits) を参照し、サーバーのCPU・メモリや保存先の費用も個別に確認する。

## Googleテスト環境

以下は `AUTH_PROVIDER=firebase` を指定した既存構成向け。

1. 専用Firebaseプロジェクトに対応するGoogle Cloudプロジェクトで、Sheets API、Drive API、Docs APIを有効にする。同じプロジェクトに保存先用のGoogle OAuth Webクライアントを用意し、専用の空の管理ブックを作成する。FirebaseでGoogleログインとメール・パスワード認証を有効にし、管理者が登録した初期OwnerのUIDを確認する。Google OAuthのリダイレクトURIは `${APP_BASE_URL}/api/v1/auth/storage/callback` とする。Phase 1はローカル起動で検証し、Cloud RunはPhase 8で扱う。 [Firebaseプロジェクトの仕組み](https://firebase.google.com/docs/projects/learn-more)
2. 管理ブックを操作するADCの主体に、当該ブックの編集権限とFirebase Admin SDKのユーザー確認に必要な権限を付与する。管理ブックはサービス用の保存先、各ワークスペースのDriveとSheetsはOwnerがWebから許可したアカウントの保存先となる。既定ではOwnerのマイドライブ直下に作成する。`DRIVE_ROOT_FOLDER_ID` を指定する場合は、OAuthクライアントで利用可能なフォルダを使用する。
3. `.env.example` をもとに `APP_MODE=google`、専用の `APP_ENV_ID` とID類を設定する。UUIDを1つ発行して `WORKSPACE_CREATOR_IDS` に設定し、初期OwnerのUIDと併せて初期化コマンドに指定する。GoogleからダウンロードしたWeb OAuthクライアントJSONは `GOOGLE_OAUTH_CLIENT_CONFIG_FILE` で指定できる。クライアントIDとシークレットファイルを個別に設定する方法も利用できる。秘密ファイルは `.secrets` 等の除外先に置き、モード0600とする。サーバーのOAuth保存ディレクトリはモード0700とする。
4. Composeでは `docker compose run --rm backend python -m scripts.initialize_system --owner-uid <UID> --owner-id <UUID> --username <USERNAME>` を実行してから起動する。直接起動する場合は設定をプロセスに渡し、`apps/backend` で同じモジュールを `uv run --frozen python -m scripts.initialize_system` から実行する。管理ブックへの接続、環境の一致、スキーマをAPI起動時に確認する。パスワード経路はFirebaseのWeb APIキーを利用し、ADCの主体にはカスタムトークンの署名権限が必要となる。WebとAPIは `APP_BASE_URL` に設定した同じOriginで使用する。
5. Webからログイン、作成、Google接続、初期化再開を実行する。専用のテストワークスペースで `python -m scripts.verify_google <workspace_id>` をAPIと同じ設定で実行すると、Managementスキーマの確認と合成Google Docの作成・書き込み・再読込・ゴミ箱移動を行う。

公開登録を無効化した環境で初期OwnerにGoogleログインを付ける場合は、初回に事前登録済みのユーザー名とパスワードでログインし、画面上部の「Googleログインを連携」を選ぶ。連携後の再ログインと、ワークスペースの「Google を接続」で行う保存先の認可はそれぞれ確認する。

OAuthの更新トークンは環境別のサーバー側SQLiteに保持する。ローカルテスト向けの暫定実装で、Composeでは専用ボリュームを使う。クラウドでの永続化方式は[実装計画](roadmap.md#レビューが必要な事項)で決める。OAuth再認可を行うときは、初回接続と同じGoogleアカウントを使う。

バックエンドのパスワード照合には既定で `NEXT_PUBLIC_FIREBASE_API_KEY` を使う。WebキーにHTTPリファラー制限を設定している場合は、同じFirebaseプロジェクトでサーバー側からIdentity Toolkit APIを呼べるキーを `FIREBASE_WEB_API_KEY` に設定する。別のローカル設定ファイルは `HUB_ENV_FILE=<path> docker compose --env-file <path> …` で指定できる。

予約済み操作が `needs_repair` の場合、初期化を再開するとDriveの操作IDタグを照合する。作成を試みた記録があり、対応するファイルを確認できない場合は再開しても保留を維持する。管理者が作成結果を調査する。

## ローカル構成の設計

Phase 1で `docker-compose.yml`、Webとバックエンドのイメージ、`.env.example`、`.gitignore` を追加する。Next.js 3000、API 8000を既定の開発ポートとし、ホスト側公開はloopbackに限定する。WebからのRESTは同一オリジンのルーティングを基本にする。実Google連携にはネット接続が必要。自動テストは外部APIを置き換える。

| 予定設定 | 用途 |
| --- | --- |
| APP_ENV_ID、APP_BASE_URL、API_BASE_URL | 環境ID、Webの正規URL、内部API |
| AUTH_PROVIDER | sheets または firebase。WebとAPIで統一 |
| FIREBASE_PROJECT_ID、NEXT_PUBLIC_FIREBASE_* | 検証対象Firebase環境と、Web SDK用公開設定。Google API OAuth資格情報を入れない |
| SYSTEM_SPREADSHEET_ID、DRIVE_ROOT_FOLDER_ID | 当該環境の保存先 |
| GOOGLE_OAUTH_CLIENT_ID、GOOGLE_OAUTH_CLIENT_SECRET_FILE | Google保存先OAuthのクライアントとsecret参照 |
| MCP_RESOURCE_URL、MCP_ISSUER_URL | MCPのaudienceと許可する認可サーバー |
| SECRETS_PROVIDER、LOCAL_SECRETS_DIR | サーバー側秘密情報の取得先 |

1. 必要な場合だけテスト用Firebaseを用意する。Google OAuthクライアント、専用ブックとフォルダを用意し、設定の環境IDと一致させる。
2. ローカル秘密ファイルを環境別のGit除外先へ保存。Google OAuthリダイレクト、Firebaseの認証済みドメインは実URLに登録する。
3. Composeを起動。ヘルスチェックは生存と準備を分離し、外部API呼び出しを毎回行わない。初期化コマンドと検証コマンドを実行し、テスト用Ownerでログインする。
4. 別環境はCompose project名、ネットワーク、秘密ファイルと外部接続設定を変え、同じ環境状態を共有しない。

## Cloud Run

- WebとAPIは環境別のCloud Runサービス。MCPは同じAPIプロセスに置く。ブラウザーを同一オリジンにする場合はWebから固定したAPI URLへ転送し、利用者認証をAPIで再検証する。公開HTTPSのMCP URLでもアプリ認証を必須とする。MCPのlong-lived接続、タイムアウト、応答形式とCloud Runのリクエスト制限を実測する。
- 課金はリクエストベース、最小0、初期のAPI最大1を案とする。コンテナは `PORT` で待ち受け、設定・秘密情報・保存先が揃わなければ準備完了にしない。Sheetsの書き込みを伴うデプロイではメンテナンス中に改訂を切り替え、旧改訂の書き込みを終了してから再開する。スケーリング上限は排他制御として使わない。 [Cloud Run 最大インスタンス数](https://docs.cloud.google.com/run/docs/configuring/max-instances)
- 専用サービスアカウントに必要なSecretのみ許可し、Google OAuthやMCPの発行鍵をSecret Managerで管理する。GitHub Actionsは短命のGCP資格情報を使う。CIでテスト・ビルド・依存検査、承認済みブランチからデプロイ、テスト環境でスモーク確認、稼働改訂切り替え。ロールバック時にはシートのスキーマ互換性を検査する。 [Cloud RunのSecret設定](https://docs.cloud.google.com/run/docs/configuring/services/secrets)
- Apps Scriptの時間トリガーは環境別に設定し、起動時刻に幅がある前提で処理対象日まで追いつく。同期・繰り返しを小分けにする。バックエンドで登録済みの進捗と実行IDを確認し、トリガー再実行に耐える。 [Apps Scriptトリガー](https://developers.google.com/apps-script/guides/triggers/installable) · [Apps Scriptの割当](https://developers.google.com/apps-script/guides/services/quotas)

## 保全・費用

監視対象はCloud Runのリクエスト・CPU・メモリ・ネットワーク、レジストリ、ログ取り込み・保存、Secretの有効バージョンとアクセス、Firebase/Identity Platform、Sheets/DriveとApps Scriptの割当。Sheets APIは同じ分のリクエストをまとめ、429/一時エラーに指数バックオフとジッターを使う。再試行前に書き込み結果を照合する。 [Sheets API割当](https://developers.google.com/workspace/sheets/api/limits)

コストは初期テスト環境で実測し、月間件数、転送量、実行時間、ログ量を見積もる。予算アラートを設定し、ログ保存期間とイメージ世代を管理する。無料枠は請求先単位で共有され、アラート自体は課金を停止しない。費用超過時は不要なサービス・試験環境・トリガーを確認し、業務停止を伴う措置は運用者が判断する。 [Cloud Run料金](https://cloud.google.com/run/pricing) · [Secret Manager料金](https://cloud.google.com/secret-manager/pricing) · [Cloud Billingの予算](https://docs.cloud.google.com/billing/docs/how-to/budgets)

対象環境内でスプレッドシートのコピー、DriveのファイルIDと復旧に必要なリソースを保全。バックアップの閲覧権限、復元・参照の再付与、コスト、保存期間を運用者が決める。個人環境への業務データのコピーは行わない。接続失効・競合増加・トリガー失敗・割当超過は環境と操作IDで追跡する。

## 定期実行（繰り返し・整合性検査）

1. 32バイト以上のランダム値を `JOB_SECRET_FILE` が指すファイル（権限0600）に保存し、APIを再起動する。未設定ならジョブ用エンドポイントは無効。
2. `cd apps/backend && PYTHONPATH=. uv run --frozen python -m scripts.job_key <workspace_id> recurrence` で、そのワークスペースと種別に限定した鍵を作る。環境の秘密値そのものはスケジューラーに渡さない。
3. ローカル運用では `scripts/run_jobs.py <workspace_id> [--reconcile]` をcronやsystemdタイマーから1日1回実行する。同じ日の再実行は1回分として扱われる。
4. APIを公開HTTPSで運用する場合は [apps/apps-script](../apps/apps-script/Code.gs) をApps Scriptに貼り、スクリプトプロパティを設定して `installTrigger` を一度実行する。Apps ScriptはループバックのAPIには到達できない。鍵を無効にするには `JOB_SECRET_FILE` を差し替える（全ワークスペースの鍵が変わる）。
