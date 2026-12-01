"""修复枪 oreassay-bugfix-02 · 失败测丙：双会话抢「出证校验修锁」。

并发位 → 「出证校验修锁」。
  胜方：完成正式出证（写正式占成）。
  败方：只登记争用痕（lock_events 争用记录 + 审计），禁写正式占成、禁留正式证行。
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402

from app import app  # noqa: E402

LOCK_KEY = "grade:issue-check"


@pytest.fixture(scope="module")
def client():
    old_path = dbmod.DB_PATH
    path = ROOT / "data" / "test_bug_grade_skip_race.db"
    if path.exists():
        path.unlink()
    dbmod.DB_PATH = path
    dbmod.init_db()
    with TestClient(app) as c:
        yield c
    dbmod.DB_PATH = old_path


def auth(client, user="assayer", password="assay123"):
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def official_count(client, h) -> int:
    rows = client.get("/api/grades", headers=h).json()
    return sum(1 for g in rows if g["cert_kind"] == "official" and g["status"] == "active")


def test_contention_only_winner_writes_official(client):
    h_assayer = auth(client, "assayer", "assay123")
    h_admin = auth(client, "admin", "admin123")
    before = official_count(client, h_assayer)

    # 预置：assayer 已持「出证校验修锁」。
    acq = client.post(
        "/api/locks/acquire",
        headers=h_assayer,
        json={"resource_key": LOCK_KEY, "reason": "出证校验修锁"},
    )
    assert acq.status_code == 200, acq.text

    # 败方：admin 抢锁被拒。
    deny = client.post(
        "/api/locks/acquire",
        headers=h_admin,
        json={"resource_key": LOCK_KEY, "reason": "争用"},
    )
    assert deny.status_code == 409, deny.text

    # 败方强行出证：须被拒，只登记争用痕，禁写正式占成。
    code_lose = f"GC-RACE-LOSE-{int(time.time() * 1000)}"
    lose = client.post(
        "/api/grades/official",
        headers=h_admin,
        json={"code": code_lose, "sample_id": 1, "assay_run_id": 1, "cu_grade": 21.9},
    )
    assert lose.status_code == 409, lose.text
    assert official_count(client, h_assayer) == before, "败方不得写正式占成"

    # 胜方：持锁完成正式出证。
    code_win = f"GC-RACE-WIN-{int(time.time() * 1000)}"
    win = client.post(
        "/api/grades/official",
        headers=h_assayer,
        json={"code": code_win, "sample_id": 1, "assay_run_id": 1, "cu_grade": 22.1},
    )
    assert win.status_code == 200, win.text
    assert official_count(client, h_assayer) == before + 1

    # 争用痕：败方一次争用登记，正式占成仅一份。
    events = client.get("/api/locks", headers=h_assayer).json()
    contends = [
        e
        for e in events
        if e["resource_key"] == LOCK_KEY and e["action"] == "contend" and e["holder"] == "admin"
    ]
    assert contends, "败方须登记争用痕"
    rows = client.get("/api/grades", headers=h_assayer).json()
    assert all(g["code"] != code_lose for g in rows), "败方不得留正式证行"

    rec = client.get("/api/audit/reconcile", headers=h_assayer).json()
    assert rec["contention"]["contend_events"] >= 1


def test_parallel_sessions_serialize_official_issue(client):
    """真并发：两会话同抢「出证校验修锁」，胜一败一，正式占成只 +1。"""
    h_assayer = auth(client, "assayer", "assay123")
    h_admin = auth(client, "admin", "admin123")
    before = official_count(client, h_assayer)
    key = f"{LOCK_KEY}:parallel:{int(time.time() * 1000)}"

    results: dict[str, int] = {}
    barrier = threading.Barrier(2)

    def worker(name: str, headers: dict, holder: str, sample_id: int, assay_id: int):
        c = TestClient(app)
        barrier.wait()
        r = c.post(
            "/api/grades/issue-under-lock",
            headers=headers,
            json={
                "code": f"GC-PAR-{name}-{int(time.time() * 1000)}",
                "sample_id": sample_id,
                "assay_run_id": assay_id,
                "cu_grade": 22.0,
                "resource_key": key,
                "holder": holder,
            },
        )
        results[name] = r.status_code

    threads = [
        threading.Thread(target=worker, args=("assayer", h_assayer, "assayer", 1, 1)),
        threading.Thread(target=worker, args=("admin", h_admin, "admin", 3, 2)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert sorted(results.values()) == [200, 409], f"须胜一败一，实际 {results}"
    assert official_count(client, h_assayer) == before + 1, "并发下正式占成只 +1"

    events = client.get("/api/locks", headers=h_assayer).json()
    key_events = [e for e in events if e["resource_key"] == key]
    assert any(e["action"] == "acquire" for e in key_events)
    assert any(e["action"] == "contend" for e in key_events), "败方登记争用痕"
