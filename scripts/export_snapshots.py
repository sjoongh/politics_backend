"""공개 GET 응답을 정적 JSON으로 내보낸다(GitHub Pages 배포용, 표준 라이브러리만 사용).

- 갱신 대상이면 API를 호출해 정상 응답(200 + success)만 채택한다. 캐시 우회 파라미터를 붙여 방금 끝난 수집 결과를 받는다.
- 갱신 대상이 아니거나 API가 실패하면 현재 배포된 Pages 파일(last-known-good)을 그대로 다시 싣는다.
  → Firestore가 쿼터로 막혀도 앱은 마지막 정상 스냅샷을 계속 받는다.

실행: python scripts/export_snapshots.py --out _site
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.snapshot_plan import SNAPSHOTS, canonical_key, choose, is_due, safe_to_deploy, valid_body  # noqa: E402

API_BASE = os.getenv("SNAPSHOT_API_BASE", "https://politicsbackend-ruby.vercel.app")
PAGES_BASE = os.getenv("SNAPSHOT_PAGES_BASE", "https://sjoongh.github.io/politics_backend")
UA = {"User-Agent": "BriefingKoreaSnapshot/1.0", "Accept": "application/json"}


def _get_json(url: str, timeout: int):
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:  # noqa: BLE001 — 네트워크·파싱 오류는 '못 받음'으로 처리
        print(f"[snapshot] {url}: {e!r}")
        return 0, None


def align_catalog(doc, ranked):
    """검색 대상·순서·전체 갱신 시각을 유지하고, 이번에 다시 확인한 동일 이슈의 공개 요약만 맞춘다."""
    body = doc.get("body") or {}
    items = body.get("data")
    if not ranked or not isinstance(items, list):
        return doc
    rows = [ranked.get(row.get("id"), row) if isinstance(row, dict) else row for row in items]
    return {**doc, "body": {**body, "data": rows}}


def run(out_dir: str) -> int:
    now = datetime.now(timezone.utc)
    os.makedirs(os.path.join(out_dir, "v1"), exist_ok=True)
    manifest = {"generated_at": now.isoformat(), "files": {}}
    prev_status, prev_manifest = _get_json(f"{PAGES_BASE}/v1/manifest.json?t={int(time.time())}", timeout=15)
    written = 0
    # 순위 목록 두 개를 먼저 조회하므로 검색 목록 갱신을 위해 API를 한 번 더 부르지 않는다.
    ranked = {}
    for entry in SNAPSHOTS:
        key = canonical_key(entry["path"], entry["params"])
        _, prev = _get_json(f"{PAGES_BASE}/v1/{entry['file']}?t={int(time.time())}", timeout=15)
        fresh = None
        if is_due(entry, prev, now):
            params = dict(entry["params"], _snapshot=int(time.time()))  # CDN 캐시 키 우회(방금 수집분)
            status, body = _get_json(f"{API_BASE}{entry['path']}?{urlencode(params)}", timeout=60)
            if valid_body(status, body):
                fresh = body
            else:
                print(f"[snapshot] {key}: API status={status} success={(body or {}).get('success')} → 이전본 유지")
        doc = choose(entry, prev, fresh, now)
        if doc is None:
            print(f"[snapshot] {key}: 정상본 없음 → 파일 생략")
            continue
        if entry["path"] == "/api/issues":
            if fresh is not None and entry["params"].get("sort") == "rank":
                data = fresh["data"]
                if isinstance(data, dict):
                    ranked.update({row["id"]: row for row in data.get("items") or []
                                   if isinstance(row, dict) and row.get("id")})
            elif fresh is None and entry["file"] == "issues-catalog-200.json":
                doc = align_catalog(doc, ranked)
        with open(os.path.join(out_dir, "v1", entry["file"]), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
        manifest["files"][entry["file"]] = {"request": doc["request"], "generated_at": doc["generated_at"],
                                            "refreshed": fresh is not None}
        written += 1
        print(f"[snapshot] {key}: {'refreshed' if fresh is not None else 'kept'} ({doc['generated_at']})")
    with open(os.path.join(out_dir, "v1", "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><meta charset=utf-8><title>BriefingKorea snapshots</title>"
                "<p>공개 데이터 스냅샷입니다. <a href=v1/manifest.json>manifest</a></p>")
    open(os.path.join(out_dir, ".nojekyll"), "w").close()
    print(f"[snapshot] files={written}/{len(SNAPSHOTS)}")
    if not safe_to_deploy(list(manifest["files"].keys()), prev_status, prev_manifest):
        print(f"[snapshot] 이미 배포된 파일을 지우게 되므로 배포 생략(이전 manifest status={prev_status})")
        return 1
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="_site")
    sys.exit(run(ap.parse_args().out))
