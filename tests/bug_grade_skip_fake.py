"""修复枪 oreassay-bugfix-02 · 失败测乙：总览把跳检正式证当齐套假绿。

夹具直接种入一张「未封样矿样上的正式证」，还原 issue_grade 无 seal check
造成的账实漂移；总览、品位证、矿批、封样、化验五处都必须见红，不得假绿。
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

DRIFT_CODE = "GC-DRIFT-FAKE"


@pytest.fixture(scope="module")
def client():
    old_path = dbmod.DB_PATH
    path = ROOT / "data" / "test_bug_grade_skip_fake.db"
    if path.exists():
        path.unlink()
    dbmod.DB_PATH = path
    dbmod.init_db()

    conn = dbmod.connect()
    try:
        conn.execute(
            "INSERT INTO grade_certs(code,sample_id,assay_run_id,cert_kind,status,cu_grade,"
            "fe_grade,au_grade,issued_at,issued_by,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                DRIFT_CODE,
                2,
                5,
                "official",
                "active",
                21.8,
                17.5,
                0.1,
                time.time(),
                "assayer",
                "缺陷复现夹具：未封样正式证",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    with TestClient(app) as c:
        yield c
    dbmod.DB_PATH = old_path


def auth(client, user="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_dashboard_flags_unsealed_official_as_drift(client):
    h = auth(client)
    d = client.get("/api/dashboard", headers=h).json()
    integrity = d.get("grade_integrity")
    assert integrity is not None, "总览须给出证校验口径"
    assert integrity["criterion"] == "出证校验修复口径"
    assert integrity["status"] == "drift", "未封样正式证存在时总览不得齐套假绿"
    assert integrity["official_on_unsealed"] >= 1
    assert d["official_grade_certs_sealed"] < d["official_grade_certs"]


def test_grades_list_exposes_sample_status_and_drift(client):
    h = auth(client)
    rows = client.get("/api/grades", headers=h).json()
    drift = [g for g in rows if g["code"] == DRIFT_CODE]
    assert len(drift) == 1
    assert drift[0]["sample_status"] == "draft", "品位证页须能判未封样正式证"
    integrity = client.get("/api/grades/integrity", headers=h).json()
    assert integrity["status"] == "drift"
    assert integrity["official_on_unsealed"] >= 1


def test_lots_and_samples_expose_seal_drift(client):
    h = auth(client)
    lots = client.get("/api/lots", headers=h).json()
    lot2 = [x for x in lots if x["id"] == 2][0]
    assert lot2["unsealed_official_certs"] >= 1, "矿批页须暴露未封样正式证"
    assert lot2["draft_samples"] >= 1
    samples = client.get("/api/samples", headers=h).json()
    s2 = [x for x in samples if x["id"] == 2][0]
    assert s2["official_certs"] >= 1, "封样页须暴露未封样却已出正式证"


def test_assays_list_exposes_unsealed_bench(client):
    h = auth(client)
    rows = client.get("/api/assays", headers=h).json()
    assert all("sample_status" in r for r in rows)
    draft_runs = [r for r in rows if r["sample_status"] == "draft"]
    assert draft_runs, "化验页须能标出未封样化验"


def test_audit_reconcile_reports_drift(client):
    h = auth(client)
    rec = client.get("/api/audit/reconcile", headers=h).json()
    assert rec["criterion"] == "出证校验修复口径"
    assert rec["status"] == "drift"
    assert any(x["code"] == DRIFT_CODE for x in rec["drift_certs"])
    assert "contention" in rec
