import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import firebase_admin
import httpx
import pytest
from fastapi.testclient import TestClient
from firebase_admin import auth

from hub.api import build_api
from hub.config import Config
from hub.demo import DemoStorage, MemoryRegistry
from hub.models import HubError
from hub.password import AttemptLimit, FirebasePasswords, PasswordLogin, PasswordReset
from hub.service import WorkspaceService


@pytest.fixture
def password_adapter(monkeypatch):
    monkeypatch.delenv("FIREBASE_AUTH_EMULATOR_HOST", raising=False)
    firebase = Mock()
    firebase.project_id = "test"
    store = FirebasePasswords(firebase, "synthetic", lambda name: "registered-id" if name == "owner" else None)

    def get_user(uid, app):
        assert app is firebase
        if uid == "registered-id":
            return SimpleNamespace(email="owner@example.test", email_verified=True, disabled=False)
        raise auth.UserNotFoundError("Not found")

    post = Mock()
    signer = Mock(return_value=b"synthetic-custom-token")
    monkeypatch.setattr("hub.password.auth.get_user", get_user)
    monkeypatch.setattr("hub.password.auth.create_custom_token", signer)
    monkeypatch.setattr("hub.password.httpx.post", post)
    return store, post, signer


def test_password_login_verifies_upstream_uid(password_adapter):
    store, post, signer = password_adapter
    post.return_value = httpx.Response(200, json={"localId": "different-id"})
    payload = PasswordLogin(username=" OWNER ", password="synthetic-value")
    with pytest.raises(HubError) as exc:
        store.login(payload, "peer")
    assert exc.value.code == "invalid_credentials"
    signer.assert_not_called()
    post.return_value = httpx.Response(200, json={"localId": "registered-id"})
    assert store.login(payload, "peer") == "synthetic-custom-token"
    signer.assert_called_once_with("registered-id", app=store.app)


def test_password_http_origin_and_uniform_responses(password_adapter):
    store, post, _ = password_adapter
    post.return_value = httpx.Response(400)
    config = Config("demo", "test", "http://localhost:3000")
    service = WorkspaceService(config.environment, MemoryRegistry(), DemoStorage(), frozenset())
    app = build_api(config, service, lambda bearer: bearer, passwords=store)
    with TestClient(app, base_url="http://localhost:8000") as client:
        data = {"username": "owner", "password": "synthetic-value"}
        login = "/api/v1/auth/password"
        reset = "/api/v1/auth/password-reset"
        headers = {"Origin": config.base_url}
        assert client.post(login, json=data, headers={"Origin": "https://other.example"}).status_code == 403
        post.assert_not_called()
        known = client.post(login, json=data, headers=headers)
        unknown = client.post(login, json=data | {"username": "unknown"}, headers=headers)
        assert known.status_code == unknown.status_code == 401
        assert known.json()["error"]["code"] == unknown.json()["error"]["code"] == "invalid_credentials"
        for username in ("owner", "unknown"):
            response = client.post(reset, json={"username": username}, headers=headers)
            assert response.status_code == 202
            assert response.json() == {"accepted": True}
            assert response.headers["cache-control"] == "no-store"
        assert post.call_args_list[-2].kwargs["json"]["email"] == "owner@example.test"
        assert post.call_args_list[-1].kwargs["json"]["email"].endswith(".invalid")


def test_password_throttle_uses_normalized_username_across_peers():
    timestamp = 0.0
    limiter = AttemptLimit(clock=lambda: timestamp)
    for index in range(8):
        limiter.check("login", str(index), "same-owner")
    with pytest.raises(HubError) as exc:
        limiter.check("login", "new-peer", "same-owner")
    assert exc.value.status == 429
    assert exc.value.retry_after
    timestamp = 301.0
    limiter.check("login", "new-peer", "same-owner")


def test_firebase_auth_emulator():
    host = os.getenv("FIREBASE_AUTH_EMULATOR_HOST")
    if not host:
        pytest.skip("Set FIREBASE_AUTH_EMULATOR_HOST to run the Firebase emulator contract")
    project = "demo-task-app"
    app = firebase_admin.initialize_app(options={"projectId": project}, name=f"test-{uuid4()}")
    email = f"synthetic-{uuid4()}@example.test"
    password = "synthetic-password"
    user = auth.create_user(email=email, password=password, email_verified=True, app=app)
    try:
        adapter = FirebasePasswords(app, "dummy-key", lambda name: user.uid if name == "owner" else None)
        custom_token = adapter.login(PasswordLogin(username="owner", password=password), "test")
        response = httpx.post(
            f"{adapter.identity_url}/v1/accounts:signInWithCustomToken", params={"key": "dummy-key"},
            json={"token": custom_token, "returnSecureToken": True}, timeout=5,
        )
        assert response.is_success
        assert auth.verify_id_token(response.json()["idToken"], app=app, check_revoked=True)["uid"] == user.uid
        for credentials in [("owner", "wrong-password"), ("unknown", password)]:
            with pytest.raises(HubError) as exc:
                adapter.login(PasswordLogin(username=credentials[0], password=credentials[1]), "test")
            assert exc.value.code == "invalid_credentials"
        adapter.reset(PasswordReset(username="owner"), "test")
        adapter.reset(PasswordReset(username="unknown"), "test")
        response = httpx.get(f"http://{host}/emulator/v1/projects/{project}/oobCodes", timeout=5)
        assert response.is_success
        entries = [code for code in response.json()["oobCodes"] if code.get("email") == email]
        assert len(entries) == 1 and entries[0]["requestType"] == "PASSWORD_RESET"
        auth.update_user(user.uid, disabled=True, app=app)
        with pytest.raises(HubError) as exc:
            adapter.login(PasswordLogin(username="owner", password=password), "test")
        assert exc.value.code == "invalid_credentials"
    finally:
        auth.delete_user(user.uid, app=app)
        firebase_admin.delete_app(app)


def test_impersonated_signing_issues_short_lived_firebase_custom_token(password_adapter):
    from google.auth import impersonated_credentials, jwt

    store, post, signer = password_adapter
    credential = Mock(spec=impersonated_credentials.Credentials)
    credential.signer_email = "synthetic@example.test"
    credential.sign_bytes.return_value = b"synthetic-signature"
    store.app.credential.get_credential.return_value = credential
    post.return_value = httpx.Response(200, json={"localId": "registered-id"})
    token = store.login(PasswordLogin(username="owner", password="synthetic-value"), "peer")
    claims = jwt.decode(token, verify=False)
    assert claims["uid"] == "registered-id"
    assert claims["iss"] == claims["sub"] == credential.signer_email
    assert claims["exp"] - claims["iat"] == 300
    credential.sign_bytes.assert_called_once()
    signer.assert_not_called()
