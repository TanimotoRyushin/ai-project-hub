"""One private Google Sheets installation per checkout, served over loopback."""
import argparse
import asyncio
import warnings
import json
import os
import re
import shutil
import socket
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from getpass import GetPassWarning
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from google.auth.exceptions import GoogleAuthError
from google.auth import credentials as google_credentials, impersonated_credentials
from google.oauth2 import service_account
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hub.config import Config, read_secret
from hub.google import Book, GoogleAPI
from hub.main import system_book, verify_system_book, verify_system_rows
from hub.models import StorageUnavailable
from hub.password import PasswordReset, Username
from hub.schema import AUTH_TABS, SYSTEM_TABS
from hub.sheets_auth import CredentialStore
from scripts.initialize_system import initialize_book
from scripts.set_password import prompt_password

ROOT = Path(__file__).resolve().parents[3]
PRIVATE = ROOT / ".secrets" / "local"
WEB = ROOT / "apps" / "web"
ORIGIN = "http://localhost:3000"
def api_port(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 5 or not 1024 <= int(value) <= 65535 or int(value) == 3000:
        raise ValueError("APIポートには3000を除く1024〜65535の番号を指定してください。")
    return int(value)


API_PORT = api_port(os.environ.get("HUB_LOCAL_API_PORT", "8000"))
API = f"http://127.0.0.1:{API_PORT}"
BOOK_ID = r"[A-Za-z0-9_-]{1,128}"


def spreadsheet_id(value: str) -> str:
    value = value.strip()
    if re.fullmatch(BOOK_ID, value):
        return value
    url = urlsplit(value)
    match = re.fullmatch(rf"/spreadsheets/(?:u/[0-9]+/)?d/({BOOK_ID})(?:/.*)?", url.path)
    if url.scheme != "https" or url.netloc != "docs.google.com" or not match:
        raise ValueError("Google スプレッドシートのURLまたはIDを指定してください。")
    return match[1]


class Installation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    environment: UUID
    owner: UUID
    username: Username
    spreadsheet: str = Field(pattern=rf"^{BOOK_ID}$")

    def environment_vars(self, directory: Path) -> dict[str, str]:
        return {
            "APP_MODE": "google", "AUTH_PROVIDER": "sheets", "APP_BASE_URL": ORIGIN,
            "APP_ENV_ID": str(self.environment), "WORKSPACE_CREATOR_IDS": str(self.owner),
            "SYSTEM_SPREADSHEET_ID": self.spreadsheet, "DRIVE_ROOT_FOLDER_ID": "",
            "GOOGLE_APPLICATION_CREDENTIALS": str(directory / "google-adc.json"),
            "GOOGLE_OAUTH_CLIENT_CONFIG_FILE": str(directory / "google-oauth.json"),
            "LOCAL_SECRETS_DIR": str(directory / "oauth"),
        } | ({"LOCAL_MCP_TOKEN_FILE": str(directory / "mcp-token")} if (directory / "mcp-token").is_file() else {})

    def save(self, path: Path) -> None:
        # Save the IDs before the first remote write. Never replace another installation.
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
            tmp.write(self.model_dump_json(indent=2))
            tmp.flush()
            os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        finally:
            Path(tmp.name).unlink()


def check_file(path: Path) -> None:
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError(f".secrets/local/{path.name} を用意し、権限を 600 にしてください。")


def check_directory(directory: Path) -> None:
    if directory.is_symlink() or not directory.is_dir() or directory.stat().st_mode & 0o077:
        raise ValueError(".secrets/local を用意し、権限を 700 にしてください。")


def check_credentials(directory: Path) -> None:
    for name in ("google-adc.json", "google-oauth.json"):
        check_file(directory / name)
    adc = json.loads(read_secret(directory / "google-adc.json"))
    if isinstance(adc, dict) and adc.get("type") == "service_account":
        return
    impersonated_adc(adc, "https://www.googleapis.com/auth/spreadsheets")


def impersonated_adc(data: object, scope: str) -> impersonated_credentials.Credentials:
    error = "gcloudで生成した権限借用用のADCまたは専用サービスアカウント鍵を指定してください。"
    if not isinstance(data, dict) or data.get("type") != "impersonated_service_account":
        raise ValueError(error)
    source = data.get("source_credentials")
    endpoint = data.get("service_account_impersonation_url")
    if (not isinstance(source, dict) or source.get("type") != "authorized_user"
            or not isinstance(endpoint, str) or not re.fullmatch(
                r"https://iamcredentials[.]googleapis[.]com/v1/projects/-/serviceAccounts/"
                r"[a-z0-9-]+@[a-z0-9-]+[.]iam[.]gserviceaccount[.]com:generateAccessToken", endpoint)
            or data.get("delegates")
            or any(item.get("universe_domain", "googleapis.com") != "googleapis.com" for item in (source, data))
            or source.get("token_uri", "https://oauth2.googleapis.com/token") != "https://oauth2.googleapis.com/token"
            or not all(isinstance(source.get(k), str) and source[k] for k in ("client_id", "client_secret", "refresh_token"))):
        raise ValueError(error)
    try:
        return impersonated_credentials.Credentials.from_impersonated_service_account_info(data, scopes=[scope])
    except (ValueError, TypeError, GoogleAuthError):
        raise ValueError(error) from None



def setup(book: Book, config: Config, profile: Installation, path: Path, reset: bool) -> None:
    store = CredentialStore(book)
    if config.environment != str(profile.environment) or profile.owner not in config.creation_users:
        raise ValueError("ローカル設定の環境と所有者を確認してください。")
    if reset:
        verify_system_book(book, config)
    else:
        if not path.exists():
            if not book.is_empty_spreadsheet():
                raise ValueError("新規設定には空のシートが1枚だけある専用ブックを指定してください。")
            profile.save(path)
        elif "SystemSettings" in book.tabs():
            verify_system_book(book, config)
        elif not book.is_empty_spreadsheet():
            raise ValueError("管理ブックに不明なデータがあります。初期化を中断しました。")
        initialize_book(book, config, None, profile.owner, "Owner", profile.username)
        if store.lookup(profile.username):
            print("初期設定は完了済みです。パスワードは変更していません。")
            return
    store.set_password(profile.owner, profile.username, prompt_password())
    if not store.lookup(profile.username):
        raise StorageUnavailable()
    print("設定が完了しました。リポジトリ直下で ./local start を実行してください。")


def web_env() -> dict[str, str]:
    # Do not pass the backend connection settings to Next.js.
    allowed = {"PATH", "HOME", "USER", "TMPDIR", "LANG", "LC_ALL", "TERM", "CI"}
    return {key: value for key, value in os.environ.items() if key in allowed} | {
        "APP_MODE": "google", "AUTH_PROVIDER": "sheets", "API_BASE_URL": API,
        "NEXT_TELEMETRY_DISABLED": "1",
    }


def check_web_build() -> None:
    if not (WEB / ".next" / "BUILD_ID").is_file() or not (WEB / "node_modules/next/dist/bin/next").is_file():
        raise ValueError("先に ./local build を実行してください。")
    routes = json.loads((WEB / ".next" / "routes-manifest.json").read_text())
    rewrites = routes["rewrites"]
    rules = rewrites if isinstance(rewrites, list) else [row for group in rewrites.values() for row in group]
    if [rule["destination"] for rule in rules] != [f"{API}/api/v1/:path*"]:
        raise ValueError("APIの転送先が異なります。./local build を実行してください。")


def check_port(port: int) -> None:
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise ValueError(f"ポート {port} を使用できません。起動済みのアプリを確認してください。") from None


def start() -> None:
    check_web_build()
    for port in (3000, API_PORT):
        check_port(port)
    backend = subprocess.Popen([
        sys.executable, "-m", "uvicorn", "hub.main:create_app", "--factory",
        "--host", "127.0.0.1", "--port", str(API_PORT), "--no-access-log", "--no-proxy-headers",
    ], cwd=ROOT / "apps" / "backend")
    processes = [backend]
    try:
        with httpx.Client(trust_env=False, timeout=1) as client:
            deadline = time.monotonic() + 120
            while backend.poll() is None and time.monotonic() < deadline:
                try:
                    if client.get(f"{API}/health/ready").is_success:
                        break
                except httpx.RequestError:
                    pass
                time.sleep(0.3)
            else:
                raise ValueError("APIを起動できませんでした。初期設定とGoogle接続を確認してください。")
        web = subprocess.Popen([
            "node", "node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port", "3000",
        ], cwd=WEB, env=web_env())
        processes.append(web)
        print(f"ブラウザーで {ORIGIN} を開いてください。終了は Ctrl+C です。", flush=True)
        while all(process.poll() is None for process in processes):
            time.sleep(0.5)
        raise ValueError("サーバーが終了しました。")
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def readonly_credentials(path: Path) -> google_credentials.Credentials:
    check_file(path)
    data = json.loads(read_secret(path))
    if not isinstance(data, dict) or data.get("type") != "service_account":
        return impersonated_adc(data, "https://www.googleapis.com/auth/spreadsheets.readonly")
    if data.get("token_uri") != "https://oauth2.googleapis.com/token":
        raise ValueError("Unexpected Google token endpoint")
    return service_account.Credentials.from_service_account_info(
        data, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
    )


def check_owner(book: Book, profile: Installation) -> bool:
    try:
        rows = book.rows_many(["SystemSettings", "SchemaVersions", "Users", "PasswordCredentials"])
    except StorageUnavailable:
        print("[要確認] 管理ブックの読み取り　接続、共有先、Sheets API、タブの見出しを確認してください。")
        return False
    print("[OK] 管理ブックの読み取り")
    try:
        verify_system_rows(rows, str(profile.environment))
    except (ValueError, StorageUnavailable):
        print("[要確認] 環境とスキーマ　同じ環境の管理ブックと installation.json を組み合わせてください。")
        return False
    print("[OK] 環境とスキーマ")
    try:
        account = CredentialStore.account_from_rows(rows, profile.username)
    except StorageUnavailable:
        print("[要確認] 初期Owner　Users と PasswordCredentials の重複や形式を確認してください。")
        return False
    if not account or account.user.id != profile.owner:
        print("[要確認] 初期Owner　有効状態と登録内容を確認し、設定途中なら ./local setup を再実行してください。")
        return False
    print("[OK] 初期Ownerの登録")
    return True


def doctor(online: bool) -> bool:
    # Do not echo exceptions: third-party messages can include credential or sheet data.
    def check(label: str, action: Callable[[], object], hint: str) -> bool:
        try:
            action()
        except (ValueError, OSError, GoogleAuthError, StorageUnavailable, KeyError, TypeError, AttributeError):
            print(f"[要確認] {label}　{hint}")
            return False
        print(f"[OK] {label}")
        return True

    ok = True
    for binary in ("node", "npm"):
        installed = shutil.which(binary) is not None
        print(f"[OK] {binary}" if installed else f"[要確認] {binary}　Node.js 22 と npm を用意してください。")
        ok &= installed
    ok &= check("WebビルドとAPI転送先", check_web_build, "./local build を実行してください。")
    for port in (3000, API_PORT):
        ok &= check(f"ポート {port}", lambda: check_port(port), "起動中のアプリを停止してください。")

    if not check("設定ディレクトリ", lambda: check_directory(PRIVATE),
                 ".secrets/local を作成し、権限を 700 にしてください。"):
        return False

    adc = PRIVATE / "google-adc.json"
    oauth = PRIVATE / "google-oauth.json"
    path = PRIVATE / "installation.json"
    try:
        credentials = readonly_credentials(adc)
    except (ValueError, OSError, GoogleAuthError, TypeError, KeyError, AttributeError):
        credentials = None
        print("[要確認] google-adc.json　権限借用用ADCまたはサービスアカウント鍵と権限 600 を確認してください。")
    else:
        print("[OK] google-adc.json")

    def check_oauth() -> None:
        check_file(oauth)
        Config("google", "local", ORIGIN, oauth_client_config_path=oauth).oauth_client_settings()

    ok &= check("google-oauth.json", check_oauth,
                f"Webクライアント、権限 600、転送先 {ORIGIN}/api/v1/auth/storage/callback を確認してください。")
    if not path.exists() and not path.is_symlink():
        print("[未設定] ./local setup で初期設定してください。")
        return False
    try:
        check_file(path)
        profile = Installation.model_validate_json(read_secret(path))
    except (OSError, ValueError):
        print("[要確認] installation.json　権限 600 とバックアップを確認してください。")
        return False
    print("[OK] installation.json")
    if credentials is None:
        return False
    if online:
        book = Book(GoogleAPI(credentials), profile.spreadsheet, SYSTEM_TABS | AUTH_TABS)
        ok &= check_owner(book, profile)
    else:
        print("[未実施] 管理ブックの読み取りは ./local doctor --online で確認できます。")
    return ok


def mcp_token(rotate: bool) -> None:
    """Create the personal MCP token for Claude Code. The token stays in a 0600 file and is never printed."""
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    check_directory(PRIVATE)
    path = PRIVATE / "mcp-token"
    if path.is_symlink():
        raise ValueError("mcp-token にシンボリックリンクは使えません。")
    if rotate and path.exists():
        path.unlink()
    if not path.exists():
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as file:
            file.write(secrets.token_urlsafe(32))
        print("MCPトークンを作成しました。" if not rotate else "MCPトークンを作り直しました。古い設定は使えません。")
    check_file(path)
    print("APIを起動し直すと有効になります（./local start）。Claude Codeには次のコマンドで登録します。")
    print(f'claude mcp add --transport http --scope user ai-project-hub {API}/mcp '
          f'--header "Authorization: Bearer $(cat {path})"')


def run(action: str, workspace: UUID | None = None, csv_path: Path | None = None) -> None:
    if action == "import":
        from scripts.import_tasks import apply, preview

        if not csv_path or not csv_path.is_absolute():
            raise ValueError("--csv にCSVの絶対パスを指定してください。")
        tasks = preview(csv_path)
        print(f"対象 {len(tasks)}件、完了 {sum(t.status_key == 'done' for t in tasks.values())}件。保留は未着手、完了日は現地正午、完了日なしは登録時刻として扱います。")
        if not workspace or not tasks:
            print("検査のみ。書き込みはありません。")
            return
        check_port(API_PORT)
    if action in ("build", "start") and (not shutil.which("node") or not shutil.which("npm")):
        raise ValueError("Node.js 22 と npm をインストールしてください。")
    if action == "build":
        for command in (["npm", "ci", "--no-audit", "--no-fund"], ["npm", "run", "build"]):
            subprocess.run(command, cwd=WEB, env=web_env(), check=True)
        return
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    check_directory(PRIVATE)
    path = PRIVATE / "installation.json"
    if path.exists() or path.is_symlink():
        check_file(path)
    check_credentials(PRIVATE)
    if path.exists():
        profile = Installation.model_validate_json(read_secret(path))
    elif action == "setup":
        book_id = spreadsheet_id(input("自分専用の空のスプレッドシートのURLまたはID "))
        username = PasswordReset(username=input("ユーザー名（英数字・_・- の3〜32文字） ")).username
        profile = Installation(environment=uuid4(), owner=uuid4(), username=username, spreadsheet=book_id)
    else:
        raise ValueError("先に ./local setup を実行してください。")
    os.environ.update(profile.environment_vars(PRIVATE))
    config = Config.from_env()
    config.oauth_client_settings()
    if action == "import" and workspace:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            asyncio.run(apply(workspace, tasks, profile.username, ORIGIN))
    elif action == "start":
        os.environ["LOCAL_SCHEDULER"] = "1"
        start()
    else:
        setup(system_book(config), config, profile, path, action == "password")


def main() -> None:
    parser = argparse.ArgumentParser(prog="./local", description="AI Project Hub ローカル運用")
    parser.add_argument("action", choices=["setup", "build", "start", "password", "doctor", "import", "mcp"])
    parser.add_argument("--rotate", action="store_true", help="mcp でトークンを作り直す")
    parser.add_argument("--csv", type=Path)
    parser.add_argument("--workspace", type=UUID)
    parser.add_argument("--online", action="store_true", help="doctor で管理ブックを読み取り専用で確認")
    args = parser.parse_args()
    if (args.csv or args.workspace) and args.action != "import":
        parser.error("--csv と --workspace は import 専用です。")
    if args.online and args.action != "doctor":
        parser.error("--online は doctor 専用です。")
    try:
        if args.action == "mcp":
            mcp_token(args.rotate)
            return
        if args.action == "doctor":
            if not doctor(args.online):
                parser.exit(1, "要確認の項目を直してから再実行してください。詳しくは docs/local.md を参照してください。\n")
            return
        run(args.action, args.workspace, args.csv)
    except KeyboardInterrupt:
        print("終了しました。")
    except (GetPassWarning, EOFError):
        parser.exit(1, "対話入力に対応した端末で実行してください。\n")
    except httpx.HTTPError:
        parser.exit(1, "ログイン情報とワークスペースの権限を確認してください。\n")
    except (GoogleAuthError, StorageUnavailable):
        parser.exit(1, "Google接続、管理ブックの共有権限、APIの有効化を確認して再実行してください。\n")
    except (ValidationError, json.JSONDecodeError):
        parser.exit(1, "ユーザー名または設定ファイルの形式が不正です。\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    except (OSError, subprocess.CalledProcessError):
        parser.exit(1, "ファイル権限と依存ツールの設定を確認してください。\n")


if __name__ == "__main__":
    main()
