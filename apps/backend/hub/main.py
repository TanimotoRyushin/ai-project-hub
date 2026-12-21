import firebase_admin
import google.auth
from fastapi import FastAPI
from firebase_admin import auth
from firebase_admin import exceptions as firebase_exceptions
from google.auth.exceptions import GoogleAuthError

from .api import build_api
from .config import Config
from .demo import DEMO_USER, DemoStorage, MemoryRegistry
from .google import Book, GoogleAPI, SheetsRegistry, fingerprint, unique
from collections.abc import Callable

from .models import HubError, StorageUnavailable, User
from .oauth import OAuthStorage
from .password import FirebasePasswords
from .records import Row
from .schema import AUTH_TABS, SYSTEM_TABS
from .sheets_auth import CredentialStore, SheetsAuth
from .service import WorkspaceService

SYSTEM_SCOPE = "https://www.googleapis.com/auth/spreadsheets"


def system_book(config: Config) -> Book:
    if not config.system_book:
        raise ValueError("SYSTEM_SPREADSHEET_ID is required")
    credentials, _ = google.auth.default(scopes=[SYSTEM_SCOPE])
    schema = SYSTEM_TABS | AUTH_TABS if config.auth_provider == "sheets" else SYSTEM_TABS
    return Book(GoogleAPI(credentials), config.system_book, schema)


def verify_system_book(google_book: Book, config: Config) -> None:
    verify_system_rows(google_book.rows_many(["SystemSettings", "SchemaVersions"]), config.environment)


def verify_system_rows(rows: dict[str, list[Row]], environment: str) -> None:
    binding = unique(rows["SystemSettings"], "key", "environment")
    if not binding or binding.get("value") != f'"{environment}"':
        raise ValueError("The system spreadsheet is not initialized for APP_ENV_ID")
    versions = rows["SchemaVersions"]
    if (
        len(versions) != 1 or versions[0].get("schema_version") != 1
        or versions[0].get("checksum") != fingerprint(SYSTEM_TABS)
    ):
        raise ValueError("The system spreadsheet schema does not match this application")


def local_owner(config: Config, google_book: Book) -> Callable[[], User]:
    """The single Owner of a local installation, re-read on each MCP call so deactivation applies at once."""
    if len(config.creation_users) != 1:
        raise ValueError("Local MCP requires exactly one WORKSPACE_CREATOR_IDS entry")
    owner = next(iter(config.creation_users))

    def load() -> User:
        row = unique(google_book.rows("Users"), "id", str(owner))
        if not row or row.get("active") is not True:
            raise HubError("unauthenticated", 401, "認証してください")
        return User(id=owner, display_name=str(row.get("display_name") or ""), active=True)
    return load


def create_app() -> FastAPI:
    config = Config.from_env()
    if config.mode == "demo":
        demo = DemoStorage()
        service = WorkspaceService(config.environment, MemoryRegistry(), demo, frozenset({DEMO_USER.id}))

        def verify_demo(token: str) -> str:
            if token != "demo-owner":
                raise HubError("unauthenticated", 401, "認証してください")
            return token

        return build_api(config, service, verify_demo, demo=demo)

    if not config.creation_users:
        raise ValueError("WORKSPACE_CREATOR_IDS is required")
    client_id, client_secret = config.oauth_client_settings()
    google_book = system_book(config)
    verify_system_book(google_book, config)
    google_book.rows_many(["Users", "Memberships", "Workspaces", "SystemLogs", "StorageConnections"])
    registry = SheetsRegistry(google_book)
    oauth = OAuthStorage(
        config.local_secrets, config.environment, client_id,
        client_secret, f"{config.base_url}/api/v1/auth/storage/callback",
        config.drive_root, registry,
    )
    service = WorkspaceService(config.environment, registry, oauth, config.creation_users)
    if config.auth_provider == "sheets":
        google_book.rows("PasswordCredentials")
        return build_api(config, service, oauth=oauth, sheets_auth=SheetsAuth(CredentialStore(google_book)),
                         mcp_user=local_owner(config, google_book) if config.local_mcp_token_file else None,
                         scheduler=service.scheduled_run if config.local_scheduler else None)

    if not config.firebase_project or not config.firebase_web_api_key:
        raise ValueError("Firebase settings are required for AUTH_PROVIDER=firebase")
    firebase_app = firebase_admin.initialize_app(options={"projectId": config.firebase_project})

    def verify(token: str) -> str:
        try:
            return auth.verify_id_token(token, app=firebase_app, check_revoked=True)["uid"]
        except (auth.InvalidIdTokenError, auth.UserDisabledError, auth.UserNotFoundError, ValueError):
            raise HubError("unauthenticated", 401, "認証してください") from None
        except (firebase_exceptions.FirebaseError, GoogleAuthError):
            raise StorageUnavailable() from None

    def verify_account(uid: str) -> None:
        try:
            user = auth.get_user(uid, app=firebase_app)
        except auth.UserNotFoundError:
            raise HubError("unauthenticated", 401, "認証してください") from None
        except (firebase_exceptions.FirebaseError, GoogleAuthError):
            raise StorageUnavailable() from None
        if user.disabled:
            raise HubError("unauthenticated", 401, "認証してください")

    passwords = FirebasePasswords(firebase_app, config.firebase_web_api_key, registry.uid_for_username)
    return build_api(config, service, verify, oauth=oauth, verify_account=verify_account, passwords=passwords)
