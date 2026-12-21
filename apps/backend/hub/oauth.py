import base64
import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from urllib.parse import urlencode
from uuid import UUID

import httpx
from google.oauth2.credentials import Credentials

from .google import GoogleAPI, GoogleWorkspaceStorage, SheetsRegistry
from .models import HubError, StorageUnavailable

TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SCOPES = ("openid", "https://www.googleapis.com/auth/drive.file")
STATE_TTL = 600


class OAuthStorage:
    def __init__(
        self, directory: Path, environment: str, client_id: str, client_secret: str,
        callback: str, drive_root: str | None, registry: SheetsRegistry | None = None,
    ) -> None:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.stat().st_mode & 0o077:
            raise ValueError("The OAuth directory must have mode 0700")
        self.path = directory / f"{environment}.sqlite3"
        descriptor = os.open(self.path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        os.close(descriptor)
        if self.path.stat().st_mode & 0o077:
            raise ValueError("The OAuth database must have mode 0600")
        self.environment = environment
        self.client_id = client_id
        self.client_secret = client_secret
        self.callback = callback
        self.drive_root = drive_root
        self.registry = registry
        with self.database() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS oauth_states (
                state TEXT PRIMARY KEY, browser TEXT NOT NULL, verifier TEXT NOT NULL,
                uid TEXT NOT NULL, workspace TEXT NOT NULL, expires INTEGER NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS oauth_connections (
                workspace TEXT PRIMARY KEY, subject TEXT NOT NULL,
                refresh_token TEXT NOT NULL, scopes TEXT NOT NULL
            )""")

    @contextmanager
    def database(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def digest(value: str) -> str:
        return hashlib.sha256(value.encode()).hexdigest()

    def start(self, uid: str, workspace: UUID) -> tuple[str, str]:
        state, browser, verifier = (secrets.token_urlsafe(48) for _ in range(3))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        timestamp = int(time.time())
        with self.database() as db:
            db.execute("DELETE FROM oauth_states WHERE expires <= ?", (timestamp,))
            db.execute(
                "INSERT INTO oauth_states VALUES (?, ?, ?, ?, ?, ?)",
                (self.digest(state), self.digest(browser), verifier, uid, str(workspace), timestamp + STATE_TTL),
            )
        query = urlencode({
            "client_id": self.client_id, "redirect_uri": self.callback, "response_type": "code",
            "state": state, "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
            "code_challenge": challenge, "code_challenge_method": "S256",
        })
        return f"https://accounts.google.com/o/oauth2/v2/auth?{query}", browser

    def consume(self, state: str, browser: str) -> tuple[str, UUID, str]:
        with self.database() as db:
            row = db.execute(
                """DELETE FROM oauth_states WHERE state = ? AND browser = ? AND expires > ?
                   RETURNING uid, workspace, verifier""",
                (self.digest(state), self.digest(browser), int(time.time())),
            ).fetchone()
        if row is None:
            raise HubError("invalid_oauth_state", 400, "Google 接続の有効期限が切れました")
        uid, workspace, verifier = row
        return uid, UUID(workspace), verifier

    def complete(self, workspace: UUID, owner: UUID, code: str, verifier: str) -> None:
        try:
            response = httpx.post(TOKEN_URL, timeout=15, data={
                "code": code, "code_verifier": verifier, "client_id": self.client_id,
                "client_secret": self.client_secret, "redirect_uri": self.callback,
                "grant_type": "authorization_code",
            })
            response.raise_for_status()
            token = response.json()
            scopes = token["scope"].split()
            if SCOPES[1] not in scopes or not token.get("refresh_token"):
                raise ValueError()
            response = httpx.get(
                USERINFO_URL, timeout=15, headers={"Authorization": f"Bearer {token['access_token']}"},
            )
            response.raise_for_status()
            subject = response.json()["sub"]
            if not isinstance(subject, str) or not subject:
                raise ValueError()
        except (httpx.HTTPError, KeyError, ValueError, TypeError):
            raise StorageUnavailable() from None
        active_subject = self.registry.storage_subject(workspace) if self.registry else None
        if active_subject and active_subject != subject:
            raise HubError("connection_mismatch", 409, "初回接続と同じ Google アカウントを選択してください")
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT subject FROM oauth_connections WHERE workspace = ?", (str(workspace),),
            ).fetchone()
            if previous and previous[0] != subject:
                raise HubError("connection_mismatch", 409, "初回接続と同じ Google アカウントを選択してください")
            db.execute(
                "INSERT OR REPLACE INTO oauth_connections VALUES (?, ?, ?, ?)",
                (str(workspace), subject, token["refresh_token"], json.dumps(scopes)),
            )
        if self.registry:
            self.registry.record_connection(workspace, owner, subject, scopes)

    def connection(self, workspace: UUID) -> GoogleWorkspaceStorage | None:
        with self.database() as db:
            row = db.execute(
                "SELECT subject, refresh_token, scopes FROM oauth_connections WHERE workspace = ?", (str(workspace),),
            ).fetchone()
        if row is None:
            return None
        subject, refresh_token, scopes = row
        if self.registry and self.registry.storage_subject(workspace) != subject:
            return None
        credentials = Credentials(
            token=None, refresh_token=refresh_token, token_uri=TOKEN_URL,
            client_id=self.client_id, client_secret=self.client_secret, scopes=json.loads(scopes),
        )
        return GoogleWorkspaceStorage(GoogleAPI(credentials), self.environment, self.drive_root)
