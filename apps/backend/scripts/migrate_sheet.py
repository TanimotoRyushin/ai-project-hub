"""Migrate a task sheet exported as Sheets values JSON ({"values": [[...], ...]}) into a workspace.

  PYTHONPATH=. uv run --frozen python -m scripts.migrate_sheet <workspace_id> <values.json> [--apply]

Without --apply it only checks and prints the plan. Stop ./local start first.
"""
import argparse
import json
import os
from pathlib import Path
from uuid import UUID

from scripts.local import PRIVATE, Installation
from hub.config import Config, read_secret


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("workspace_id", type=UUID)
    parser.add_argument("values", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    profile = Installation.model_validate_json(read_secret(PRIVATE / "installation.json"))
    os.environ.update(profile.environment_vars(PRIVATE))
    from hub.google import SheetsRegistry
    from hub.main import local_owner, system_book
    from hub.models import Principal
    from hub.oauth import OAuthStorage
    from hub.service import WorkspaceService

    config = Config.from_env()
    client_id, secret = config.oauth_client_settings()
    book = system_book(config)
    registry = SheetsRegistry(book)
    storage = OAuthStorage(config.local_secrets, config.environment, client_id, secret,
                           f"{config.base_url}/api/v1/auth/storage/callback", config.drive_root, registry)
    service = WorkspaceService(config.environment, registry, storage, config.creation_users)
    actor = Principal(environment=config.environment, user=local_owner(config, book)(), source="rest")
    rows = json.loads(args.values.read_text(encoding="utf-8"))["values"]
    result = service.migrate_sheet(actor, args.workspace_id, rows, not args.apply)
    result.pop("project_ids", None)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
