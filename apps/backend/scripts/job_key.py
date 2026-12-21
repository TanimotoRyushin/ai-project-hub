"""Print the signing key for one workspace and job kind, for the Apps Script property HUB_JOB_KEY."""
import argparse
from uuid import UUID

from hub.config import Config, read_secret
from hub.jobs import job_key


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace_id", type=UUID)
    parser.add_argument("kind", choices=["recurrence", "reconcile"])
    args = parser.parse_args()
    config = Config.from_env()
    if config.job_secret_path is None:
        raise SystemExit("JOB_SECRET_FILE is not set")
    print(job_key(read_secret(config.job_secret_path), config.environment, args.workspace_id, args.kind))


if __name__ == "__main__":
    main()
