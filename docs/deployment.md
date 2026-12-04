# デプロイと運用（案）

## ローカルデモ

[README](../README.md#デモを起動) の手順で起動する。Webは3000、APIは8000を既定とし、Composeのホスト側公開はループバックに束縛する。APIの `/health/live` と `/health/ready` は起動後の外部APIを呼び出さない。

## Googleテスト環境

1. 個人の専用テスト環境にFirebase、Google OAuth Webクライアント、空の管理ブックを用意し、Sheets API、Drive API、Docs APIを有効にする。FirebaseでGoogleログインを有効にし、初期OwnerのUIDを確認する。Google OAuthのリダイレクトURIは `${APP_BASE_URL}/api/v1/auth/storage/callback` とする。
2. 管理ブックを操作するADCの主体に、当該ブックの編集権限とFirebase Admin SDKのユーザー確認に必要な権限を付与する。管理ブックはサービス用の保存先、各ワークスペースのDriveとSheetsはOwnerがWebから許可したアカウントの保存先となる。既定ではOwnerのマイドライブ直下に作成する。`DRIVE_ROOT_FOLDER_ID` を指定する場合は、OAuthクライアントで利用可能なフォルダを使用する。
3. `.env.example` をもとに `APP_MODE=google`、専用の `APP_ENV_ID` とID類を設定する。UUIDを1つ発行して `WORKSPACE_CREATOR_IDS` に設定し、初期OwnerのUIDと併せて初期化コマンドに指定する。秘密ファイルは `.secrets` 等の除外先に置き、OAuthクライアントシークレットはモード0600とする。サーバーのOAuth保存ディレクトリはモード0700とする。
4. Composeでは `docker compose run --rm backend python -m scripts.initialize_system --owner-uid <UID> --owner-id <UUID>` を実行してから起動する。直接起動する場合は設定をプロセスに渡し、`apps/backend` で `uv run --frozen python -m scripts.initialize_system --owner-uid <UID> --owner-id <UUID>` を実行する。管理ブックへの接続、環境の一致、スキーマをAPI起動時に確認する。
5. Webからログイン、作成、Google接続、初期化再開を実行する。専用のテストワークスペースで `python -m scripts.verify_google <workspace_id>` をAPIと同じ設定で実行すると、Managementスキーマの確認と合成Google Docの作成・書き込み・再読込・ゴミ箱移動を行う。

OAuthの更新トークンは環境別のサーバー側SQLiteに保持する。ローカルテスト向けの暫定実装で、Composeでは専用ボリュームを使う。クラウドでの永続化方式は[実装計画](roadmap.md#レビューが必要な事項)で決める。OAuth再認可を行うときは、初回接続と同じGoogleアカウントを使う。

予約済み操作が `needs_repair` の場合、初期化を再開するとDriveの操作IDタグを照合する。作成を試みた記録があり、対応するファイルを確認できない場合は再開しても保留を維持する。管理者が作成結果を調査する。

## ローカル構成の設計

Phase 1で `docker-compose.yml`、Webとバックエンドのイメージ、`.env.example`、`.gitignore` を追加する。Next.js 3000、API 8000を既定の開発ポートとし、ホスト側公開はloopbackに限定する。WebからのRESTは同一オリジンのルーティングを基本にする。実Google連携にはネット接続が必要。自動テストは外部APIを置き換える。

| 予定設定 | 用途 |
| --- | --- |
| APP_ENV_ID、APP_BASE_URL、API_BASE_URL | 環境ID、Webの正規URL、内部API |
| FIREBASE_PROJECT_ID、NEXT_PUBLIC_FIREBASE_* | 検証対象Firebase環境と、Web SDK用公開設定。Google API OAuth資格情報を入れない |
| SYSTEM_SPREADSHEET_ID、DRIVE_ROOT_FOLDER_ID | 当該環境の保存先 |
| GOOGLE_OAUTH_CLIENT_ID、GOOGLE_OAUTH_CLIENT_SECRET_FILE | Google保存先OAuthのクライアントとsecret参照 |
| MCP_RESOURCE_URL、MCP_ISSUER_URL | MCPのaudienceと許可する認可サーバー |
| SECRETS_PROVIDER、LOCAL_SECRETS_DIR | サーバー側秘密情報の取得先 |

1. テスト用Firebase、Google OAuthクライアント、専用ブックとフォルダを用意し、設定の環境IDと一致させる。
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
