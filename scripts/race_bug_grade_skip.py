"""双会话锁压脚本 · 点名 race_bug_grade_skip。

并发位「出证校验修锁」：两个会话同抢同一 resource_key。
  胜方 → 写正式占成（正式品位证 +1）。
  败方 → 只登记争用痕（lock_events.action='contend'），禁写正式占成。

用法：
    PYTHONPATH=backend python3 scripts/race_bug_grade_skip.py
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402

from app import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

RACE_NAME = "race_bug_grade_skip"
LOCK_KEY = "grade:issue-check"


def _client() -> TestClient:
    return TestClient(app)


def _auth(c: TestClient, user: str, password: str) -> dict:
    r = c.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _official_count(c: TestClient, h: dict) -> int:
    rows = c.get("/api/grades", headers=h).json()
    return sum(1 for g in rows if g["cert_kind"] == "official" and g["status"] == "active")


def main() -> int:
    db_path = Path(os.environ.get("RACE_DB", ROOT / "data" / f"{RACE_NAME}.db"))
    if db_path.exists():
        db_path.unlink()
    dbmod.DB_PATH = db_path
    dbmod.init_db()

    with _client() as boot:
        h_assayer = _auth(boot, "assayer", "assay123")
        h_admin = _auth(boot, "admin", "admin123")
        before = _official_count(boot, h_assayer)

    key = f"{LOCK_KEY}:{RACE_NAME}:{int(time.time() * 1000)}"
    results: dict[str, int] = {}
    barrier = threading.Barrier(2)

    def worker(name: str, headers: dict, sample_id: int, assay_id: int, role: str):
        c = _client()
        barrier.wait()
        r = c.post(
            "/api/grades/issue-under-lock",
            headers=headers,
            json={
                "code": f"GC-RBGS-{name[0].upper()}-{int(time.time() * 1000) % 10_000_000:07d}",
                "sample_id": sample_id,
                "assay_run_id": assay_id,
                "cu_grade": 22.0,
                "resource_key": key,
                "holder": role,
            },
        )
        results[name] = r.status_code

    threads = [
        threading.Thread(target=worker, args=("assayer", h_assayer, 1, 1, "assayer")),
        threading.Thread(target=worker, args=("admin", h_admin, 3, 2, "admin")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    with _client() as check:
        after = _official_count(check, h_assayer)
        events = check.get("/api/locks", headers=h_assayer).json()
        contends = [
            e for e in events if e["resource_key"] == key and e["action"] == "contend"
        ]
        rec = check.get("/api/audit/reconcile", headers=h_assayer).json()

    print(f"[{RACE_NAME}] 会话结果: {results}")
    print(f"[{RACE_NAME}] 正式证 before={before} after={after} delta={after - before}")
    print(f"[{RACE_NAME}] 争用痕: {[(c['holder'], c['action']) for c in contends]}")
    print(f"[{RACE_NAME}] 账实对账: status={rec['status']} 未封样漂移={rec['official_on_unsealed']}")

    ok = (
        sorted(results.values()) == [200, 409]
        and after - before == 1
        and bool(contends)
        and rec["official_on_unsealed"] == 0
    )
    print(f"[{RACE_NAME}] {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
