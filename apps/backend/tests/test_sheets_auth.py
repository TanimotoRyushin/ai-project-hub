from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from hub.api import build_api
from hub.config import Config
from hub.demo import DEMO_USER, DemoStorage, MemoryRegistry
from hub.google import Book, fingerprint, record
from hub.models import StorageUnavailable
from hub.oauth import OAuthStorage
from hub.schema import AUTH_TABS, SYSTEM_TABS
from hub.service import WorkspaceService
from hub.sheets_auth import CredentialStore, SESSION_TTL, SheetsAuth, encode_password

ORIGIN = "https://hub.example.test"
HEADERS = {"Origin": ORIGIN}
LOGIN = "/api/v1/auth/password"
ME = "/api/v1/auth/me"
SESSION = "/api/v1/auth/session"
DATA = {"username": " Owner ", "password": "synthetic-test-password"}


@pytest.fixture(scope="module")
def encoded():
    return encode_password(SecretStr(DATA["password"]))


@pytest.fixture
def setup(encoded):
    book = Mock(spec=Book)
    rows = {
        "Users": [DEMO_USER.model_dump(mode="json") | {"username": "owner"}],
        "PasswordCredentials": [record({"user_id": str(DEMO_USER.id), "password_hash": encoded})],
    }
    book.rows_many.return_value = rows
    now = [0.0]
    auth = SheetsAuth(CredentialStore(book), lambda: now[0])
    config = Config("google", "unit-test", ORIGIN)
    service = WorkspaceService(config.environment, MemoryRegistry(), DemoStorage(), frozenset({DEMO_USER.id}))
    oauth = Mock(spec=OAuthStorage)
    oauth.start.return_value = ("https://accounts.example.test", "synthetic-browser")
    with TestClient(build_api(config, service, sheets_auth=auth, oauth=oauth), base_url=ORIGIN) as client:
        client.oauth = oauth
        yield client, rows, now, book


def login(client):
    response = client.post(LOGIN, headers=HEADERS, json=DATA)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert all(value in cookie for value in ["__host-hub_session=", "httponly", "secure", "samesite=lax"])
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == client.get(SESSION).json()
    return HEADERS | {"X-CSRF-Token": response.json()["data"]["csrf_token"]}


def test_session_and_csrf(setup):
    client, _, _, book = setup
    assert client.get(ME, headers={"Authorization": "Bearer demo-owner"}).status_code == 401
    assert client.post(LOGIN, json=DATA).status_code == 403
    book.rows_many.assert_not_called()
    headers = login(client)
    assert client.get(ME, headers=headers).json()["data"] == DEMO_USER.model_dump(mode="json")
    assert book.rows_many.call_count == 2
    assert client.get(ME).status_code == 403
    path = "/api/v1/workspaces"
    headers["Idempotency-Key"] = "synthetic-creation"
    for invalid in [{"Origin": "https://other.example"}, {"X-CSRF-Token": "bad"}]:
        assert client.post(path, headers=headers | invalid, json={"name": "Test"}).status_code == 403
    assert client.post(path, headers=headers, json={"name": "Test"}).status_code == 202
    assert client.post("/api/v1/auth/password-reset", headers=HEADERS, json={"username": "owner"}).status_code == 404
    token = client.cookies["__Host-hub_session"]
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 200
    assert not client.cookies
    client.cookies.set("__Host-hub_session", token)
    assert client.get(ME, headers=headers).status_code == 401
    book.batch.assert_not_called()


def test_login_failures_and_rate_limit(setup):
    client, rows, _, book = setup
    for payload in [DATA | {"username": "unknown"}, DATA | {"password": "incorrect"}]:
        result = client.post(LOGIN, headers=HEADERS, json=payload)
        assert result.status_code == 401 and result.json()["error"]["code"] == "invalid_credentials"
        assert not client.cookies
    rows["Users"][0]["active"] = False
    assert client.post(LOGIN, headers=HEADERS, json=DATA).status_code == 401
    book.rows_many.side_effect = StorageUnavailable()
    for _ in range(6):
        assert client.post(LOGIN, headers=HEADERS, json=DATA).status_code == 503
    assert client.post(LOGIN, headers=HEADERS, json=DATA).status_code == 429


@pytest.mark.parametrize("reason", ["disabled", "reset", "expired", "removed"])
def test_revocation(setup, reason):
    client, rows, now, _ = setup
    headers = login(client)
    if reason == "disabled":
        rows["Users"][0]["active"] = False
    elif reason == "reset":
        rows["PasswordCredentials"][0]["password_hash"] = encode_password(SecretStr(DATA["password"]))
    elif reason == "removed":
        rows["PasswordCredentials"].clear()
    else:
        now[0] += SESSION_TTL
    assert client.get(ME, headers=headers).status_code == 401
    assert client.get(SESSION).status_code == 401


def test_password_registration(setup):
    _, rows, _, book = setup
    tab = "PasswordCredentials"
    book.tabs.return_value = {tab: 42}
    adapter = Book(Mock(), "synthetic", AUTH_TABS)
    book.append.side_effect = adapter.append
    book.update.side_effect = adapter.update
    store = CredentialStore(book)
    password = SecretStr(DATA["password"])
    with pytest.raises(ValueError):
        store.set_password(DEMO_USER.id, "owner", SecretStr("short"))
    with pytest.raises(ValueError):
        store.set_password(uuid4(), "owner", password)
    book.batch.assert_not_called()
    store.set_password(DEMO_USER.id, "owner", password)
    updated = book.update.call_args.args[-1]
    assert updated["version"] == 2 and updated["id"] == rows[tab][0]["id"]
    assert updated["password_hash"] != rows[tab][0]["password_hash"]
    rows[tab].clear()
    store.set_password(DEMO_USER.id, "owner", password)
    assert book.append.call_args.args[-1]["user_id"] == str(DEMO_USER.id)
    assert DATA["password"] not in str(book.batch.call_args_list)


def test_duplicate_and_malformed_entries_fail_closed(setup):
    client, rows, _, _ = setup
    entries = rows["PasswordCredentials"]
    entries.append(entries[0])
    assert client.post(LOGIN, headers=HEADERS, json=DATA).status_code == 503
    entries.pop()
    entries[0]["password_hash"] = "unknown"
    assert client.post(LOGIN, headers=HEADERS, json=DATA).status_code == 503


def test_provider_selection(monkeypatch):
    monkeypatch.setenv("APP_MODE", "google")
    monkeypatch.setenv("APP_ENV_ID", "unit-test")
    monkeypatch.delenv("AUTH_PROVIDER", raising=False)
    monkeypatch.delenv("FIREBASE_PROJECT_ID", raising=False)
    assert Config.from_env().auth_provider == "sheets"
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "demo-test")
    assert Config.from_env().auth_provider == "firebase"
    monkeypatch.setenv("AUTH_PROVIDER", "sheets")
    assert Config.from_env().auth_provider == "sheets"
    monkeypatch.setenv("AUTH_PROVIDER", "invalid")
    with pytest.raises(ValueError):
        Config.from_env()


def test_storage_callback_bound_to_login(setup):
    client, _, _, _ = setup
    headers = login(client) | {"Idempotency-Key": "storage-test"}
    response = client.post("/api/v1/workspaces", headers=headers, json={"name": "Test"})
    workspace = UUID(response.json()["data"]["workspace_id"])
    callback = "/api/v1/auth/storage/callback?state=synthetic&code=synthetic"

    def start():
        result = client.post(f"/api/v1/workspaces/{workspace}/storage/oauth/start", headers=headers)
        assert result.status_code == 200
        binding, target = client.oauth.start.call_args.args
        assert binding != client.cookies["__Host-hub_session"]
        client.oauth.consume.return_value = (binding, target, "synthetic-verifier")

    start()
    assert client.get(callback, follow_redirects=False).headers["location"].endswith("storage=connected")
    client.oauth.complete.assert_called_once_with(workspace, DEMO_USER.id, "synthetic", "synthetic-verifier")
    start()
    login(client)
    assert client.get(callback, follow_redirects=False).headers["location"].endswith("storage=error")
    assert client.oauth.complete.call_count == 1


def test_system_initialization_and_migration(monkeypatch):
    from scripts import initialize_system

    config = Config("google", "unit-test", ORIGIN, frozenset({DEMO_USER.id}))
    book = Mock(spec=Book)
    monkeypatch.setattr(initialize_system.Config, "from_env", lambda: config)
    monkeypatch.setattr(initialize_system, "system_book", lambda _: book)
    book.tabs.return_value = {"Users": 1}
    book.rows.return_value = []
    initialize_system.initialize(None, DEMO_USER.id, "Owner", "owner")
    row = book.append.call_args.args[-1]
    assert row["firebase_uid"] is None and row["username"] == "owner"
    assert row["id"] == str(DEMO_USER.id)
    book.rows.return_value = [row | {"firebase_uid": "synthetic-uid"}]
    book.batch.reset_mock()
    initialize_system.initialize(None, DEMO_USER.id, "Owner", "owner")
    book.batch.assert_not_called()
    with pytest.raises(ValueError):
        initialize_system.initialize(None, DEMO_USER.id, "Owner", "different")


def test_google_boot_without_firebase(monkeypatch, tmp_path):
    from hub import main

    config = Config("google", "unit-test", ORIGIN, frozenset({DEMO_USER.id}), local_secrets=tmp_path)
    book = Mock(spec=Book)
    tabs = {
        "SystemSettings": [{"key": "environment", "value": '"unit-test"'}],
        "SchemaVersions": [{"schema_version": 1, "checksum": fingerprint(SYSTEM_TABS)}],
        "PasswordCredentials": [],
    }
    book.rows.side_effect = tabs.__getitem__
    book.rows_many.side_effect = lambda names: {key: tabs.get(key, []) for key in names}
    monkeypatch.setattr(main.Config, "from_env", lambda: config)
    monkeypatch.setattr(main.Config, "oauth_client_settings", lambda _: ("synthetic", "synthetic"))
    monkeypatch.setattr(main, "system_book", lambda _: book)
    initialize = Mock(side_effect=AssertionError("Unexpected Firebase use"))
    monkeypatch.setattr(main.firebase_admin, "initialize_app", initialize)
    with TestClient(main.create_app(), base_url=ORIGIN) as client:
        assert client.get(SESSION).status_code == 401
    initialize.assert_not_called()
