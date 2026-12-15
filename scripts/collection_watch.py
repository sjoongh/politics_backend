"""매시간 점검. --dispatch 없이 실행하면 원격 읽기만 한다."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import subprocess
import sys

import httpx

REPO = "sjoongh/politics_backend"
WORKFLOW = "news-collect.yml"
NEWS = "https://politicsbackend-ruby.vercel.app/api/news/list"
GRACE = timedelta(minutes=75)


def utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def decision(now, latest, runs):
    if now - utc(latest) <= GRACE:
        return "fresh"
    if not runs:
        return "unknown"
    for run in runs:
        if run["status"] != "completed":
            return "busy"
        if now - utc(run["createdAt"]) < timedelta(minutes=55):
            return "recent"
        if run["conclusion"] == "success" and now - utc(run["updatedAt"]) <= GRACE:
            return "recent"
    return "delayed"


def gh(*args):
    return subprocess.run(["gh", *args, "--repo", REPO], check=True, timeout=45,
                          capture_output=True, text=True).stdout


def check(now, dispatch=False):
    response = httpx.get(NEWS, params={"limit": 1, "_": int(now.timestamp())}, timeout=15)
    response.raise_for_status()
    result = response.json()
    if not result["success"]:
        raise ValueError("수집 시각 조회 실패")
    latest = result["data"]["articles"][0]["published_at"]
    runs = json.loads(gh("run", "list", "--workflow", WORKFLOW, "--branch", "main", "--limit", "20",
                         "--json", "status,conclusion,createdAt,updatedAt"))
    state = decision(now, latest, runs)
    if state == "delayed" and dispatch:
        gh("workflow", "run", WORKFLOW, "--ref", "main")
        state = "requested"
    return state, utc(latest).isoformat()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dispatch", action="store_true")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    try:
        print(now.isoformat(), *check(now, args.dispatch))
    except Exception as error:
        # 조회 실패나 불명확한 요청 결과로 자동 재시도하지 않는다.
        print(now.isoformat(), "error", type(error).__name__, file=sys.stderr)
        sys.exit(1)
