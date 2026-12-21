import hashlib
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from uuid import UUID

from pydantic import SecretStr, ValidationError

from .google import Book, fingerprint, record, unique
from .models import HubError, StorageUnavailable, User
from .password import AttemptLimit, PasswordLogin
from .records import Row

SESSION_TTL = 8 * 3600
PASSWORD_FORMAT = re.compile(r"scrypt-v1\$([0-9a-f]{32})\$([0-9a-f]{64})")
_hash_lock = Lock()


def derive(password: SecretStr, salt: bytes) -> str:
    # Bound peak memory even when many requests arrive at once.
    with _hash_lock:
        return hashlib.scrypt(
            password.get_secret_value().encode(), salt=salt, n=2**17, r=8, p=1,
            maxmem=160 * 1024**2, dklen=32,
        ).hex()


def encode_password(password: SecretStr) -> str:
    if not 15 <= len(password.get_secret_value()) <= 4096:
        raise ValueError("Use a password with 15 to 4096 characters")
    salt = secrets.token_bytes(16)
    return f"scrypt-v1${salt.hex()}${derive(password, salt)}"


def matches(password: SecretStr, encoded: str) -> bool:
    parts = PASSWORD_FORMAT.fullmatch(encoded)
    # Unknown users and disabled accounts incur the same password work.
    salt = bytes.fromhex(parts[1]) if parts else secrets.token_bytes(16)
    actual = derive(password, salt)
    return secrets.compare_digest(actual, parts[2] if parts else "0" * 64) and parts is not None


@dataclass(frozen=True)
class Account:
    user: User
    encoded: SecretStr


class CredentialStore:
    def __init__(self, book: Book) -> None:
        self.book = book

    def lookup(self, username: str) -> Account | None:
        return self.account_from_rows(self.book.rows_many(["Users", "PasswordCredentials"]), username)

    @staticmethod
    def account_from_rows(rows: dict[str, list[Row]], username: str) -> Account | None:
        user = unique(rows["Users"], "username", username)
        if not user or user.get("active") is not True:
            return None
        try:
            profile = User.model_validate(user)
        except ValidationError:
            raise StorageUnavailable() from None
        if unique(rows["Users"], "id", str(profile.id)) != user:
            raise StorageUnavailable()
        entry = unique(rows["PasswordCredentials"], "user_id", str(profile.id))
        if not entry:
            return None
        encoded = entry.get("password_hash")
        if not isinstance(encoded, str) or not PASSWORD_FORMAT.fullmatch(encoded):
            raise StorageUnavailable()
        return Account(profile, SecretStr(encoded))

    def set_password(self, user_id: UUID, username: str, password: SecretStr) -> None:
        encoded = encode_password(password)
        tab = "PasswordCredentials"
        tab_id = self.book.tabs()[tab]
        rows = self.book.rows_many(["Users", tab])
        user = unique(rows["Users"], "id", str(user_id))
        if not user or user.get("active") is not True or unique(rows["Users"], "username", username) != user:
            raise ValueError("Expected an active user with the specified UUID and username")
        previous = unique(rows[tab], "user_id", str(user_id))
        fields: Row = {"user_id": str(user_id), "password_hash": encoded}
        if previous:
            item = record(fields, str(previous["id"]), previous)
            change = self.book.update(tab, tab_id, rows[tab].index(previous) + 1, item)
        else:
            change = self.book.append(tab, tab_id, record(fields))
        self.book.batch([change])


@dataclass(frozen=True)
class Session:
    username: str
    revision: str
    expires: float
    csrf: str


def revision(account: Account) -> str:
    return fingerprint([str(account.user.id), account.encoded.get_secret_value()])


def unauthenticated() -> HubError:
    return HubError("unauthenticated", 401, "ログインしてください")


class SheetsAuth:
    def __init__(self, store: CredentialStore, clock: Callable[[], float] = monotonic) -> None:
        self.store = store
        self.clock = clock
        self.limiter = AttemptLimit(clock)
        self.sessions: dict[str, Session] = {}
        self.lock = Lock()

    def login(self, data: PasswordLogin, peer: str, previous: str) -> tuple[str, str]:
        self.limiter.check("login", peer, data.username)
        account = self.store.lookup(data.username)
        encoded = account.encoded.get_secret_value() if account else ""
        if not matches(data.password, encoded) or not account:
            raise HubError("invalid_credentials", 401, "ユーザー名またはパスワードを確認してください")
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        now = self.clock()
        with self.lock:
            self.sessions = {k: v for k, v in self.sessions.items() if v.expires > now}
            self.sessions.pop(previous, None)
            self.sessions[token] = Session(data.username, revision(account), now + SESSION_TTL, csrf)
        return token, csrf

    def logout(self, token: str) -> None:
        with self.lock:
            self.sessions.pop(token, None)

    def session(self, token: str) -> Session:
        with self.lock:
            session = self.sessions.get(token)
            if not session or session.expires <= self.clock():
                self.sessions.pop(token, None)
                raise unauthenticated()
            return session

    def verify(self, token: str) -> User:
        session = self.session(token)
        account = self.store.lookup(session.username)
        if not account or revision(account) != session.revision:
            self.logout(token)
            raise unauthenticated()
        return account.user
