# セキュリティ設計（案）

## Webログインと認可

### Sheets認証

登録済みのUsersとPasswordCredentialsをサーバーだけが読み、UUIDで結び付ける。ユーザー名をASCII小文字に正規化し、重複や不正なハッシュ、読み取り障害は認証を拒否する。管理ブックの編集権限はアカウントや権限を変更できる管理者権限として扱う。シート保護だけでは閲覧制限にならない。資格情報をAPI応答、ログ、ワークスペース、AIコンテキストに含めない。

パスワードはランダムな16バイトのソルトとscrypt（N=2^17、r=8、p=1、出力32バイト）で処理し、定数時間比較する。計算はプロセスごとに直列化して同時メモリ使用量を抑える。未登録・無効でも同じ負荷の照合を行い、失敗応答を揃える。5分間にユーザー名ごと8回、接続元ごと60回まで試行できる。[OWASPのパスワード保存指針](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)

セッションIDとCSRFトークンはそれぞれ32バイトの乱数から生成する。セッションIDはHttpOnly、SameSite=LaxのCookieで渡し、HTTPSではSecureと__Host-接頭辞を使用する。期限は8時間で延長しない。ログアウトで破棄し、パスワード変更や無効化は次の本人確認時に検出する。業務APIはCSRFトークンを要求し、変更時はOriginも確認する。保存先OAuthのコールバックは開始時のセッションIDのハッシュ、専用Cookie、stateを照合して再認証し、Owner権限を確認する。[OWASPのセッション管理指針](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)

### Firebase認証を選んだ場合

Firebaseを本人確認に使う。日常運用では公開登録を無効化し、初期Ownerは管理者経路で作成する。バックエンドはFirebase Admin SDKでIDトークンの署名・有効期限・issuer・audience・UIDを確認し、無効化・失効を検査する。次にUsersの有効状態とMembershipを検証する。Firebaseに登録されていてもUsersに事前登録されていないUIDに業務データは渡さない。Googleログインは既存アカウントに本人確認後リンクする手順を検証する。公開登録無効状態でリンク・ログインが成立しない場合は、管理者によるGoogleプロバイダー事前リンクを検証し、対応方式の承認を取る。メール一致だけで自動統合しない。 [Firebaseユーザー](https://firebase.google.com/docs/auth/users) · [IDトークン検証](https://firebase.google.com/docs/auth/admin/verify-id-tokens) · [アカウント連携](https://firebase.google.com/docs/auth/web/account-linking)

ユーザー名は正規化（ASCII小文字、英数字・ハイフン・アンダースコア、3〜32文字案）して環境内で一意に管理する。管理者作成だけを提供し、採番と重複検証を直列化する。パスワード認証案では、バックエンドがユーザー名からUIDを取り、Firebase Admin SDKからメールを引き、Firebaseのパスワード照合を呼ぶ。照合で返るUIDが登録UIDと一致した場合に同じUIDの短命custom tokenをWebへ渡し、Firebase SDKでセッションを開始する。上流のID/更新トークンは破棄し、レスポンス・ログに残さない。未登録は同等の検証経路と揃えた失敗応答を検証する。Firebaseの列挙保護・パスワード規程・上流割当と、IP＋正規化ユーザー名単位のアプリ試行制限を併用する。プロセス内制限の再起動・多重稼働時の弱さを検証し、必要なら入口側に永続的な制限を追加する。再設定は同じ受付応答を返し、既知の検証済みメールにFirebaseの再設定通知を送る。 [Firebase Auth REST](https://firebase.google.com/docs/reference/rest/auth) · [Firebase security checklist](https://firebase.google.com/support/guides/security-checklist)

アプリのBearerはFirebase SDKのセッション管理に委ねる。CORSは環境別の既知オリジンに限る。OAuth開始からコールバックまで、短命の署名済みstateをユーザー、ワークスペース、PKCE、redirect URIに束縛し、一回性を確認する。コールバックの開始主体確認には短命の Secure・HttpOnly・SameSite=Lax セッションを用いる案。Cookie認証を使う経路ではOriginとCSRFトークンを検証する。セッション応答のキャッシュを禁止する。

| 権限 | 範囲 |
| --- | --- |
| Viewer | 許可された業務データの読み取り。資料本文の権限はDriveでも確認 |
| Member | Viewerに加えてプロジェクト・タスク・タグ・稼働・報告・共有コンテキストの編集。作者条件を適用 |
| Admin | Memberに加えて定義変更、インポート、競合確認・解決 |
| Owner | Adminに加えてストレージ接続、環境内のワークスペース無効化。将来の所属管理 |

## Google APIと秘密情報

パスワードと再設定の入口では、WebのOriginを完全一致で検証する。試行制限は正規化したユーザー名とAPIが接続を受けた相手の両方に適用する。単一プロセスのメモリ内で集計するため、再起動すると集計をリセットする。ComposeでWebを経由したリクエストの相手はWebコンテナに集約される。再設定は、登録済みでメール確認済みのFirebaseアカウントを対象とし、受付の応答形式を揃える。

Phase 1のGoogle Storage OAuthは、サーバーに保存した短命かつ一回限りのstateとPKCEを使用する。Firebase方式では開始時のFirebase UID、対象ワークスペース、HttpOnly Cookieをstateに結び付け、コールバックでFirebaseアカウントとOwner権限を再確認する。ローカルの更新トークンは環境別のSQLiteに保存し、管理ブックの接続記録にはGoogle subject、スコープと資格情報の参照だけを保持する。ローカルの平文保存はモード0700のディレクトリとモード0600のファイルに限定する。

- Webログイン、Google Storage OAuth、MCP認可、定期ジョブを別の資格情報として管理する。Google APIはサーバーでコード交換・更新を行い、接続先の環境ID・ワークスペース・Google subjectを検証する。
- Hub作成ファイルには `drive.file` を第一候補とする。既存ファイルはIDを入力しただけでは権限を得られない。Google Pickerでのファイル単位付与は通常、短命Googleアクセストークンをブラウザーで扱う。指示書のフロントエンド資格情報非露出と関係するため、標準経路にするには確認が必要。候補は短命でファイル単位に制限したPicker向けアクセストークンを許可する方式、またはサーバー専用OAuthトークンに必要な読み取りスコープを追加する方式。後者はスコープが広がるため適用環境・審査・保存先を別途確認する。クライアントシークレット・更新トークン・永続資格情報はサーバーのみ。 [Drive OAuth scopes](https://developers.google.com/workspace/drive/api/guides/api-specific-auth) · [Google Picker](https://developers.google.com/workspace/drive/picker/guides/overview)
- ローカルは環境別の権限0600の除外ファイルまたはOSキーチェーンに保持し、コンテナに必要な値だけread-onlyで渡す。クラウドは専用サービスアカウントからSecret Managerにアクセスする。更新トークンは接続単位のsecretまたは環境単位に暗号化された安全なサーバー保存を比較し、初期は接続単位を候補とする。環境単位の方式には同時更新と個別失効の対策が必要。更新トークンを環境変数へ一括展開しない。
- ExternalのTesting状態ではDrive等を含む認可の更新トークンは通常7日で失効する。Internalの適格性、公開状態、検証要否とWorkspace管理者の許可を個別検証する。期限切れと取り消しは `reauth_required` として扱い、自動処理を保留し再接続を案内する。 [Google OAuthのトークン失効条件](https://developers.google.com/identity/protocols/oauth2)
- Apps Scriptは環境別の専用アカウントでトリガーを所有する。提案ではScript Propertiesに短命署名用の限定キーを保存し、リクエスト本文のハッシュ・時刻・workspace・kind・run_idを検証する。編集者は資格情報にアクセスしうるため、専用Scriptの編集者を絞り、鍵は権限制限・ローテーション・失効可能にする。ジョブは実行IDを照合し再送を重複処理しない。

## Remote MCP

OAuth 2.1を満たす認可サーバーを選定する。候補はFastMCP OAuth Proxyを既存IdPと組み合わせる方式と、互換性を満たす管理型認可サーバー。接続主体は不変なissuer・subjectから事前登録された内部ユーザーへ対応付け、メールでは自動対応しない。API側は署名、issuer、audience、期限、スコープを検証し、リソースとワークスペースを再認可する。認可サーバーの永続状態と費用も選定条件。接続検証が済むまでリモート公開を保留する。 [FastMCP OAuth Proxy](https://gofastmcp.com/docs/servers/auth/oauth-proxy) · [MCP Authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization)

## データ保護・運用

| 対象 | 防御・運用 |
| --- | --- |
| 入出力 | 型・大きさ・MIME検証。HTMLのエスケープ、Markdownの安全な描画、危険なURLスキームを拒否。Cookie属性とCSPを設定 |
| SSRF | 登録された外部URLは表示用。サーバーが呼べるURLは既知のGoogle API・認可先に制限。新たにメタデータURLを取得する場合はリダイレクト先を含め公開HTTPS・到達先を制約 |
| Sheets | 文字列を型指定。不正数式を隔離。CSVを出すときは計算式として解釈されうる文字列を無害化。保護範囲はシート所有者による編集を完全には止められない |
| AI資料 | 本文は出典付きの参照データ。情報開示や書き込みの可否はサーバー権限と明示確認で決定。アセット本文・手順文からツール権限を変更しない |
| 監査 | トークン、パスワード、本文、機密識別子を通常ログに出さない。変更差分の保存はフィールドの許可リストと伏字を使用。復旧用の保全値はAdmin以上に限定 |
| 依存 | CIでロックされた依存の脆弱性を確認し、Actionsは最小権限かつ信頼できるコミットに固定。シークレット更新、公開URL、エラーログを定期確認 |
| 環境分離 | GCP、Firebase、OAuth、Cloud Run、Secret Manager、Sheets/Drive、ログ、キャッシュ、MCP、Scriptを環境ごとに分離。組織の承認範囲内で業務利用 |
| 接続解除 | ワークスペースを停止し、OAuth許可とMCPセッションを失効。アプリの接続・所属を無効化し、トリガーを停止して保存トークン・キャッシュを破棄。Driveのアクセス権と各環境のランチャー登録を点検 |

## Phase 5〜7の追加事項

- 資料・指示・引き継ぎの本文は `trust:"untrusted_data"` や `notice` 付きの参照データとして返し、MCPのツール権限やスコープを変更しない。外部リンクは保存時に取得しない。
- Driveの操作は `drive.file` の範囲に限る。Hubが作成したか利用者がアプリに付与したファイルだけ読める。アクセスできない場合は403 `drive_access_denied`。読み取りは5MiBまで、本文の更新はHub作成の資料だけ。
- 変更履歴の `before`・`after` と整合性の修復はOwner/Adminに限る。修復はETag代わりの行ハッシュを照合し、修復後の値を再検査してから保存する。
- ジョブはワークスペースと種別に限定した派生鍵のHMAC署名、5分の時刻許容、`run_id` の冪等性で保護する。比較は定数時間。
