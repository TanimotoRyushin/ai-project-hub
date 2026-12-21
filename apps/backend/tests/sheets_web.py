"""Loopback-only Playwright backend with a synthetic account and no Google connections."""
from unittest.mock import Mock

import uvicorn
from pydantic import SecretStr

from hub.api import build_api
from hub.config import Config
from hub.demo import DEMO_USER, DemoStorage, MemoryRegistry
from hub.google import Book
from hub.service import WorkspaceService
from hub.sheets_auth import CredentialStore, SheetsAuth, encode_password


if __name__ == "__main__":
    book = Mock(spec=Book)
    book.rows_many.return_value = {
        "Users": [DEMO_USER.model_dump(mode="json") | {"username": "owner"}],
        "PasswordCredentials": [{
            "user_id": str(DEMO_USER.id), "password_hash": encode_password(SecretStr("synthetic-test-password")),
        }],
    }
    config = Config("google", "unit-test", "http://127.0.0.1:3218")
    storage = DemoStorage()
    service = WorkspaceService(config.environment, MemoryRegistry(), storage, frozenset({DEMO_USER.id}))
    app = build_api(config, service, demo=storage, sheets_auth=SheetsAuth(CredentialStore(book)))
    uvicorn.run(app, host="127.0.0.1", port=8218, access_log=False)
