"""业务写路径策略 — 封样、品位证、扣湿、交割、发运。"""
from __future__ import annotations

import sqlite3

from fastapi import HTTPException

from locks import try_acquire


def require_lot_open(conn: sqlite3.Connection, lot_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM ore_lots WHERE id=?", (lot_id,)).fetchone()
    if not row:
        raise HTTPException(404, "矿批不存在")
    if row["status"] not in ("open", "assaying", "settling"):
        raise HTTPException(409, f"矿批状态为 {row['status']}，不可继续取样封样")
    return row


def require_sample_sealed(conn: sqlite3.Connection, sample_id: int) -> sqlite3.Row:
    # 修复枪 oreassay-bugfix-02 · 事故案签「跳封样校验埋雷案」
    # 出证校验修复口径：出证必经封样校验（甲路径整笔拒写回滚，乙路径升正前同窗校验）。
    row = conn.execute("SELECT * FROM sample_seals WHERE id=?", (sample_id,)).fetchone()
    if not row:
        raise HTTPException(404, "矿样不存在")
    if row["status"] != "sealed":
        raise HTTPException(409, "须先封样冻结方可出具正式品位证")
    return row


def list_official_on_unsealed(conn: sqlite3.Connection) -> list[dict]:
    """账实对账：正式品位证却挂在未封样矿样上的漂移行。"""
    rows = conn.execute(
        """
        SELECT gc.id, gc.code, gc.cert_kind, gc.status, gc.cu_grade,
               ss.code sample_code, ss.status sample_status, ss.lot_id
        FROM grade_certs gc
        JOIN sample_seals ss ON ss.id = gc.sample_id
        WHERE gc.cert_kind='official' AND gc.status='active' AND ss.status!='sealed'
        ORDER BY gc.id
        """
    ).fetchall()
    return [dict(r) for r in rows]


def grade_integrity(conn: sqlite3.Connection) -> dict:
    """出证校验修复口径：正式行数与已封样实况对账。"""
    active = conn.execute(
        "SELECT COUNT(*) c FROM grade_certs WHERE cert_kind='official' AND status='active'"
    ).fetchone()["c"]
    sealed = conn.execute(
        """
        SELECT COUNT(*) c FROM grade_certs gc
        JOIN sample_seals ss ON ss.id = gc.sample_id
        WHERE gc.cert_kind='official' AND gc.status='active' AND ss.status='sealed'
        """
    ).fetchone()["c"]
    drift = list_official_on_unsealed(conn)
    return {
        "criterion": "出证校验修复口径",
        "status": "drift" if drift else "clean",
        "official_certs_active": active,
        "official_certs_sealed": sealed,
        "official_on_unsealed": len(drift),
        "drift_certs": drift,
    }


def count_official_certs(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT COUNT(*) c FROM grade_certs WHERE cert_kind='official' AND status='active'"
    ).fetchone()["c"]


def require_moisture_locked(conn: sqlite3.Connection, lot_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM moisture_cuts WHERE lot_id=? AND status='locked' ORDER BY id DESC LIMIT 1",
        (lot_id,),
    ).fetchone()
    if not row:
        raise HTTPException(409, "须先锁定扣湿系数方可回写交割吨位")
    return row


def require_official_grade(conn: sqlite3.Connection, lot_id: int) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT gc.* FROM grade_certs gc
        JOIN sample_seals ss ON ss.id = gc.sample_id
        WHERE ss.lot_id=? AND gc.cert_kind='official' AND gc.status='active'
        ORDER BY gc.id DESC LIMIT 1
        """,
        (lot_id,),
    ).fetchone()
    if not row:
        raise HTTPException(409, "须有有效正式品位证方可交割")
    return row


def require_settle_posted(conn: sqlite3.Connection, lot_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM settle_tonnes WHERE lot_id=? AND status='posted' ORDER BY id DESC LIMIT 1",
        (lot_id,),
    ).fetchone()
    if not row:
        raise HTTPException(409, "须先回写交割吨位方可发运放行")
    return row


def guard_write_path(
    conn: sqlite3.Connection,
    resource_key: str,
    holder: str,
    *,
    mandatory: bool = True,
) -> None:
    """争用关键写路径时尝试持有化验台锁。"""
    if not try_acquire(conn, resource_key, holder, "写路径守卫"):
        if mandatory:
            raise HTTPException(409, f"写路径资源被占用：{resource_key}")