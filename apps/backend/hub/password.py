import os
import re
from collections import deque
from collections.abc import Callable
from threading import Lock
from time import monotonic, time
from typing import Annotated, Literal
from urllib.parse import urlsplit

import firebase_admin
import httpx
from firebase_admin import auth
from firebase_admin import exceptions as firebase_exceptions
from google.auth import crypt, impersonated_credentials, jwt
from google.auth.exceptions import GoogleAuthError
from pydantic import BaseModel, ConfigDict, SecretStr, StringConstraints, field_validator

from .models import HubError, StorageUnavailable

IDENTITY_HOST = "https://identitytoolkit.googleapis.com"
UNKNOWN_EMAIL = "hub-password-lookup@example.invalid"
UNKNOWN_UID = "hub-password-lookup-reserved"
FIREBASE_TOKEN_AUDIENCE = "https://identitytoolkit.googleapis.com/google.identity.identitytoolkit.v1.IdentityToolkit"
Username = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_-]{3,32}$")]


class PasswordReset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Username

    @field_validator("username", mode="before")
    @classmethod
    def normalize(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) and value.isascii() else value


class PasswordLogin(PasswordReset):
    password: SecretStr

    @field_validator("password")
    @classmethod
    def check_length(cls, value: SecretStr) -> SecretStr:
        if not 1 <= len(value.get_secret_value()) <= 4096:
            raise ValueError("Invalid password length")
        return value


class AttemptLimit:
    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self.clock = clock
        self.entries: dict[tuple[str, str, str], deque[float]] = {}
        self.lock = Lock()

    def check(self, action: Literal["login", "reset"], peer: str, username: str) -> None:
        now = self.clock()
        period, per_peer, per_user = (300, 60, 8) if action == "login" else (900, 30, 3)
        keys = ((action, "peer", peer), (action, "user", username))
        with self.lock:
            for key, events in list(self.entries.items()):
                cutoff = now - (300 if key[0] == "login" else 900)
                while events and events[0] <= cutoff:
                    events.popleft()
                if not events:
                    del self.entries[key]
            windows = [self.entries.get(key, deque()) for key in keys]
            for events, maximum in zip(windows, (per_peer, per_user), strict=True):
                if len(events) >= maximum:
                    retry_after = max(1, int(events[0] + period - now) + 1)
                    raise HubError("rate_limited", 429, "しばらく待ってからやり直してください", retry_after)
            for key, events in zip(keys, windows, strict=True):
                events.append(now)
                self.entries[key] = events


class ImpersonatedFirebaseSigner(crypt.Signer):
    def __init__(self, credentials: impersonated_credentials.Credentials) -> None:
        self.credentials = credentials

    @property
    def key_id(self) -> str | None:
        return None

    def sign(self, message: bytes) -> bytes:
        return self.credentials.sign_bytes(message)


class FirebasePasswords:
    def __init__(
        self, app: firebase_admin.App, api_key: str,
        uid_for_username: Callable[[str], str | None], limiter: AttemptLimit | None = None,
    ) -> None:
        self.app = app
        self.api_key = api_key
        self.uid_for_username = uid_for_username
        self.limiter = limiter or AttemptLimit()
        self.identity_url = IDENTITY_HOST
        emulator = os.getenv("FIREBASE_AUTH_EMULATOR_HOST")
        if emulator:
            address = urlsplit(f"http://{emulator}")
            if (
                address.hostname not in {"127.0.0.1", "localhost", "::1"} or address.port is None
                or address.path or address.query or address.fragment or address.username or address.password
                or not str(app.project_id).startswith("demo-")
            ):
                raise ValueError("Use a loopback Firebase Auth Emulator with a demo project")
            self.identity_url = f"http://{emulator}/identitytoolkit.googleapis.com"

    def _account(self, username: str) -> tuple[str | None, auth.UserRecord | None]:
        uid = self.uid_for_username(username)
        try:
            account = auth.get_user(uid or UNKNOWN_UID, app=self.app)
        except auth.UserNotFoundError:
            return uid, None
        except (firebase_exceptions.FirebaseError, GoogleAuthError):
            raise StorageUnavailable() from None
        if not uid or account.disabled or not account.email:
            return uid, None
        return uid, account

    def _request(self, action: str, payload: dict[str, object]) -> httpx.Response:
        try:
            response = httpx.post(
                f"{self.identity_url}/v1/accounts:{action}",
                params={"key": self.api_key}, json=payload, timeout=8,
            )
        except httpx.HTTPError:
            raise StorageUnavailable() from None
        if response.status_code >= 500:
            raise StorageUnavailable()
        return response

    def login(self, payload: PasswordLogin, peer: str) -> str:
        self.limiter.check("login", peer, payload.username)
        uid, account = self._account(payload.username)
        response = self._request("signInWithPassword", {
            "email": account.email if account else UNKNOWN_EMAIL,
            "password": payload.password.get_secret_value(), "returnSecureToken": True,
        })
        if response.is_success and account and uid:
            try:
                matched = response.json()["localId"] == uid
            except (ValueError, KeyError, TypeError):
                raise StorageUnavailable() from None
            if matched:
                try:
                    return self._custom_token(uid)
                except (firebase_exceptions.FirebaseError, GoogleAuthError, ValueError):
                    raise StorageUnavailable() from None
        raise HubError("invalid_credentials", 401, "ユーザー名またはパスワードを確認してください")

    def _custom_token(self, uid: str) -> str:
        credential = self.app.credential.get_credential()
        if not isinstance(credential, impersonated_credentials.Credentials):
            return auth.create_custom_token(uid, app=self.app).decode("ascii")
        timestamp = int(time())
        issuer = credential.signer_email
        # Firebase Admin expects a crypt.Signer, while impersonated credentials expose sign_bytes.
        return jwt.encode(ImpersonatedFirebaseSigner(credential), {
            "iss": issuer, "sub": issuer, "aud": FIREBASE_TOKEN_AUDIENCE,
            "uid": uid, "iat": timestamp, "exp": timestamp + 300,
        }).decode("ascii")

    def reset(self, payload: PasswordReset, peer: str) -> None:
        self.limiter.check("reset", peer, payload.username)
        _, account = self._account(payload.username)
        email = account.email if account and account.email_verified else UNKNOWN_EMAIL
        try:
            self._request("sendOobCode", {"requestType": "PASSWORD_RESET", "email": email})
        except StorageUnavailable:
            # The acknowledgement is uniform even when Firebase cannot dispatch an email.
            return
