"""Run the daily jobs for one workspace against a local Hub API, e.g. from cron or a systemd timer.

Example crontab line (05:10 every day):
  10 5 * * * cd apps/backend && JOB_SECRET_FILE=... APP_ENV_ID=... uv run python -m scripts.run_jobs <workspace>
"""
import argparse
import json
import sys
import time
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx

from hub.config import Config, read_secret
from hub.jobs import job_key, signature


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("workspace_id", type=UUID)
    parser.add_argument("--api", default="http://127.0.0.1:8000", help="Hub API origin")
    parser.add_argument("--timezone", default="Asia/Tokyo")
    parser.add_argument("--reconcile", action="store_true", help="also record Sheets integrity findings")
    args = parser.parse_args()
    config = Config.from_env()
    if config.job_secret_path is None:
        raise SystemExit("JOB_SECRET_FILE is not set")
    secret = read_secret(config.job_secret_path)
    today = datetime.now(ZoneInfo(args.timezone)).date().isoformat()
    for kind in ["recurrence"] + (["reconcile"] if args.reconcile else []):
        payload = {"workspace_id": str(args.workspace_id), "run_id": today}
        if kind == "recurrence":
            payload["target_date"] = today
        body = json.dumps(payload).encode()
        stamp = str(int(time.time()))
        mac = signature(job_key(secret, config.environment, args.workspace_id, kind), stamp, body)
        response = httpx.post(f"{args.api.rstrip('/')}/api/v1/internal/jobs/{kind}", content=body, timeout=60,
                              headers={"Content-Type": "application/json", "X-Hub-Timestamp": stamp,
                                       "X-Hub-Signature": mac})
        if response.status_code != 200:
            print(f"{kind}: HTTP {response.status_code}", file=sys.stderr)
            raise SystemExit(1)
        data = response.json()["data"]
        if kind == "recurrence":
            print(f"recurrence: created {len(data['created_task_ids'])}, skipped {len(data['skipped'])}")
        else:
            print(f"reconcile: findings {len(data['findings'])}, new conflicts {len(data['new_conflicts'])}")


if __name__ == "__main__":
    main()
