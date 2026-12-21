import argparse
import json
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import ValidationError

from hub.config import Config
from hub.google import Book, fingerprint, now, record, unique
from hub.main import system_book
from hub.models import StorageUnavailable
from hub.password import PasswordReset
from hub.schema import SYSTEM_TABS


def initialize(uid: str | None, owner_id: UUID, display_name: str, username: str | None = None) -> None:
    config = Config.from_env()
    if config.mode != "google" or owner_id not in config.creation_users:
        raise ValueError("Set APP_MODE=google and include the owner UUID in WORKSPACE_CREATOR_IDS")
    if config.auth_provider == "sheets":
        if uid or not username:
            raise ValueError("Use --username without --owner-uid for Sheets authentication")
    elif not uid:
        raise ValueError("Firebase requires --owner-uid")
    initialize_book(system_book(config), config, uid, owner_id, display_name, username)


def initialize_book(
    book: Book, config: Config, uid: str | None, owner_id: UUID, display_name: str, username: str | None,
) -> None:
    tabs = book.tabs()
    binding = json.dumps(config.environment)
    if "SystemSettings" in tabs:
        existing = unique(book.rows("SystemSettings"), "key", "environment")
        if not existing or existing.get("value") != binding:
            raise ValueError("The existing system spreadsheet has an unknown environment")
    if "SchemaVersions" in tabs:
        versions = book.rows("SchemaVersions")
        if len(versions) != 1 or versions[0].get("schema_version") != 1 or versions[0].get("checksum") != fingerprint(SYSTEM_TABS):
            raise ValueError("The existing system spreadsheet has an unknown schema")
    book.initialize({
        "SystemSettings": [record({"key": "environment", "value": binding})],
        "SchemaVersions": [record({
            "scope": "system", "schema_version": 1, "status": "applied",
            "operation_id": str(uuid5(NAMESPACE_URL, f"ai-project-hub/{config.environment}/system/v1")),
            "checksum": fingerprint(SYSTEM_TABS), "applied_at": now(),
        })],
    })
    users = book.rows("Users")
    occupied = unique(users, "id", str(owner_id))
    existing = unique(users, "firebase_uid", uid) if uid else occupied
    named = unique(users, "username", username) if username else None
    if named and named != existing:
        raise ValueError("The username is already assigned")
    tab_id = book.tabs()["Users"]
    if existing or occupied:
        if existing != occupied or not existing or existing.get("active") is not True:
            raise ValueError("The owner UID or UUID is already assigned")
        if username and not existing.get("username"):
            values = {key: existing.get(key) for key in SYSTEM_TABS["Users"][5:]}
            values["username"] = username
            book.batch([book.update("Users", tab_id, users.index(existing) + 1,
                                    record(values, str(owner_id), existing))])
        elif username and existing.get("username") != username:
            raise ValueError("The owner already has another username")
        return
    book.batch([book.append("Users", tab_id, record({
        "firebase_uid": uid, "username": username, "display_name": display_name, "active": True, "mcp_identities": "[]",
    }, str(owner_id)))])


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize the dedicated system spreadsheet.")
    parser.add_argument("--owner-uid")
    parser.add_argument("--owner-id", required=True, type=UUID)
    parser.add_argument("--display-name", default="Owner")
    parser.add_argument("--username")
    args = parser.parse_args()
    try:
        username = PasswordReset(username=args.username).username if args.username else None
        initialize(args.owner_uid, args.owner_id, args.display_name, username)
    except StorageUnavailable:
        parser.exit(1, "Google API could not confirm the result. Check the test spreadsheet and retry.\n")
    except ValidationError:
        parser.exit(1, "Use 3 to 32 ASCII letters, digits, hyphens, or underscores for the username.\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    print("System schema and owner verified.")


if __name__ == "__main__":
    main()
