"""修复枪 oreassay-bugfix-02 · 失败测甲（缺陷：出证跳封样校验埋雷）。

正确性口径：出证校验修复口径。
  甲路径 — 未封样出证整笔拒写并回滚，品位证正式行零增。
  乙路径 — 出证意图只落影子证草案；正式零改，待封样校验恢复后原子升正。

夹具起笔「issue_grade 无 seal check」：样品 2 为 draft，另给该样补一张已完成化验单，
使出证写路径能走到正式写入点，以还原跳过封样校验的缺陷。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db as dbmod  # noqa: E402

from app import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    old_path = dbmod.DB_PATH
    path = ROOT / "data" / "test_bug_grade_skip_red.db"
    if path.exists():
        path.unlink()
    dbmod.DB_PATH = path
    dbmod.init_db()
    with TestClient(app) as c:
        yield c
    dbmod.DB_PATH = old_path


def auth(client, user="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def official_count(client, h) -> int:
    rows = client.get("/api/grades", headers=h).json()
    return sum(1 for g in rows if g["cert_kind"] == "official" and g["status"] == "active")


def _seed_completed_assay_for_draft_sample(sample_id: int = 2) -> int:
    """夹具：给未封样样品补一张已完成化验单，隔离封样校验这一条缺陷。"""
    conn = dbmod.connect()
    try:
        cur = conn.execute(
            "INSERT INTO assay_runs(code,sample_id,bench_id,status,cu_pct,fe_pct,au_gpt,s_pct,"
            "started_at,finished_at,operator,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"ASY-SKIP-{int(time.time() * 1000)}",
                sample_id,
                1,
                "completed",
                21.4,
                17.1,
                0.1,
                4.2,
                time.time(),
                time.time(),
                "assayer",
                "缺陷复现夹具：未封样已完成化验",
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def test_unsealed_official_grade_is_rejected_with_zero_official_rows(client):
    h = auth(client, "assayer", "assay123")
    assay_id = _seed_completed_assay_for_draft_sample(2)
    before = official_count(client, h)
    code = f"GC-SKIP-RED-{int(time.time() * 1000)}"
    r = client.post(
        "/api/grades/official",
        headers=h,
        json={
            "code": code,
            "sample_id": 2,
            "assay_run_id": assay_id,
            "cu_grade": 21.4,
        },
    )
    assert r.status_code == 409, r.text
    after = official_count(client, h)
    assert after == before, "未封样出证不得写入正式品位证"
    rows = client.get("/api/grades", headers=h).json()
    assert all(g["code"] != code for g in rows), "拒写后不得残留正式证行"


def test_sealed_official_grade_still_issues(client):
    h = auth(client, "assayer", "assay123")
    before = official_count(client, h)
    code = f"GC-SKIP-OK-{int(time.time() * 1000)}"
    r = client.post(
        "/api/grades/official",
        headers=h,
        json={
            "code": code,
            "sample_id": 1,
            "assay_run_id": 1,
            "cu_grade": 22.4,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["cert_kind"] == "official"
    assert official_count(client, h) == before + 1


def test_shadow_draft_on_unsealed_cannot_promote(client):
    """乙路径：未过封样校验，影子草案不得升正，正式行零增。"""
    h = auth(client, "assayer", "assay123")
    assay_id = _seed_completed_assay_for_draft_sample(2)
    before = official_count(client, h)
    code = f"GC-SHADOW-SKIP-{int(time.time() * 1000)}"
    shadow = client.post(
        "/api/grades/shadow",
        headers=h,
        json={
            "code": code,
            "sample_id": 2,
            "assay_run_id": assay_id,
            "cu_grade": 21.2,
        },
    )
    assert shadow.status_code == 200, shadow.text
    assert shadow.json()["cert_kind"] == "shadow"
    assert official_count(client, h) == before, "影子草案不得计入正式口径"
    promote = client.post(f"/api/grades/{shadow.json()['id']}/promote", headers=h)
    assert promote.status_code == 409, promote.text
    assert official_count(client, h) == before, "未过封样校验升正须整笔回滚，正式行零增"
    cert = client.get(f"/api/grades/{shadow.json()['id']}", headers=h).json()
    assert cert["cert_kind"] == "shadow"


def test_shadow_promote_atomic_when_sealed(client):
    """乙路径：封样校验恢复后，影子草案同窗原子升正为正式证。"""
    h = auth(client, "assayer", "assay123")
    before = official_count(client, h)
    code = f"GC-SHADOW-OK-{int(time.time() * 1000)}"
    shadow = client.post(
        "/api/grades/shadow",
        headers=h,
        json={
            "code": code,
            "sample_id": 1,
            "assay_run_id": 1,
            "cu_grade": 22.2,
        },
    )
    assert shadow.status_code == 200, shadow.text
    promote = client.post(f"/api/grades/{shadow.json()['id']}/promote", headers=h)
    assert promote.status_code == 200, promote.text
    assert promote.json()["cert_kind"] == "official"
    assert official_count(client, h) == before + 1
