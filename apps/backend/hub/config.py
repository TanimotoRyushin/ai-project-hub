import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID


@dataclass(frozen=True)
class Config:
    mode: Literal["demo", "google"]
    environment: str
    base_url: str
    creation_users: frozenset[UUID] = frozenset()
    firebase_project: str = ""
    system_book: str = ""
    drive_root: str | None = None
    oauth_client: str = ""
    oauth_secret_path: Path = Path(".secrets/google-client-secret")
    local_secrets: Path = Path(".secrets/oauth")
    demo_mcp_token: str = ""
    firebase_web_api_key: str = ""
    oauth_client_config_path: Path | None = None
    job_secret_path: Path | None = None
    local_mcp_token_file: Path | None = None
    local_scheduler: bool = False

    auth_provider: Literal["sheets", "firebase"] = "sheets"

    @property
    def is_https(self) -> bool:
        return self.base_url.startswith("https://")

    def oauth_client_settings(self) -> tuple[str, str]:
        if self.oauth_client_config_path is None:
            if not self.oauth_client:
                raise ValueError("GOOGLE_OAUTH_CLIENT_ID is required")
            return self.oauth_client, read_secret(self.oauth_secret_path)
        try:
            web = json.loads(read_secret(self.oauth_client_config_path))["web"]
            client_id = web["client_id"]
            client_secret = web["client_secret"]
            redirects = web.get("redirect_uris", [])
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
            raise ValueError("Expected a Google OAuth Web application JSON file") from None
        if not isinstance(client_id, str) or not client_id or not isinstance(client_secret, str) or not client_secret:
            raise ValueError("The Google OAuth Web credentials are incomplete")
        callback = f"{self.base_url}/api/v1/auth/storage/callback"
        if not isinstance(redirects, list) or callback not in redirects:
            raise ValueError("The Google OAuth Web application has no redirect URI for APP_BASE_URL")
        return client_id, client_secret

    @classmethod
    def from_env(cls) -> "Config":
        mode = os.getenv("APP_MODE", "google")
        if mode not in ("demo", "google"):
            raise ValueError("APP_MODE must be demo or google")
        environment = os.getenv("APP_ENV_ID", "demo" if mode == "demo" else "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", environment):
            raise ValueError("APP_ENV_ID is required")
        base = os.getenv("APP_BASE_URL", "http://localhost:3000").rstrip("/")
        url = urlsplit(base)
        loopback = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            url.username or url.password or url.path or url.query or url.fragment or not url.hostname
            or (url.scheme != "https" and (url.scheme != "http" or not loopback))
            or (mode == "demo" and not loopback)
        ):
            raise ValueError("APP_BASE_URL must be an HTTPS origin or a loopback URL for development")
        root = os.getenv("DRIVE_ROOT_FOLDER_ID") or None
        book = os.getenv("SYSTEM_SPREADSHEET_ID", "")
        oauth_config = os.getenv("GOOGLE_OAUTH_CLIENT_CONFIG_FILE")
        for value in filter(None, (root, book)):
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
                raise ValueError("Invalid Google storage identifier")
        provider = os.getenv("AUTH_PROVIDER") or ("firebase" if os.getenv("FIREBASE_PROJECT_ID") else "sheets")
        if provider not in ("sheets", "firebase"):
            raise ValueError("AUTH_PROVIDER must be sheets or firebase")
        return cls(
            mode, environment, base,
            creation_users=frozenset(UUID(value.strip()) for value in os.getenv("WORKSPACE_CREATOR_IDS", "").split(",") if value.strip()),
            auth_provider=provider,
            firebase_project=os.getenv("FIREBASE_PROJECT_ID", ""),
            system_book=book, drive_root=root, oauth_client=os.getenv("GOOGLE_OAUTH_CLIENT_ID", ""),
            oauth_secret_path=Path(os.getenv("GOOGLE_OAUTH_CLIENT_SECRET_FILE", ".secrets/google-client-secret")),
            local_secrets=Path(os.getenv("LOCAL_SECRETS_DIR", ".secrets/oauth")),
            demo_mcp_token=os.getenv("DEMO_MCP_TOKEN", ""),
            firebase_web_api_key=os.getenv("FIREBASE_WEB_API_KEY") or os.getenv("NEXT_PUBLIC_FIREBASE_API_KEY", ""),
            oauth_client_config_path=Path(oauth_config) if oauth_config else None,
            job_secret_path=Path(os.environ["JOB_SECRET_FILE"]) if os.getenv("JOB_SECRET_FILE") else None,
            local_mcp_token_file=Path(os.environ["LOCAL_MCP_TOKEN_FILE"]) if os.getenv("LOCAL_MCP_TOKEN_FILE") else None,
            local_scheduler=os.getenv("LOCAL_SCHEDULER") == "1",
        )


def read_secret(path: Path) -> str:
    if path.stat().st_mode & 0o077:
        raise ValueError("The OAuth credentials file must have mode 0600")
    value = path.read_text().strip()
    if not value:
        raise ValueError("The OAuth credentials file is empty")
    return value
