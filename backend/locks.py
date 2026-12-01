"""化验台资源争用锁 — lock_events 表。"""
from __future__ import annotations

import os
import sqlite3
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list

router = APIRouter(prefix="/api/locks", tags=["locks"])


class LockBody(BaseModel):
    resource_key: str
    reason: str = ""


def _new_code(prefix: str) -> str:
    return f"{prefix}-{int(time.time() * 1000) % 10_000_000:07d}-{os.urandom(4).hex()}"


def _log_lock(
    conn, resource_key: str, holder: str, action: str, reason: str = ""
) -> None:
    conn.execute(
        "INSERT INTO lock_events(code,resource_key,holder,action,reason,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (_new_code("LK" if action != "release" else "LKR"), resource_key, holder, action, reason, time.time()),
    )


def _holder(conn, resource_key: str) -> str | None:
    row = conn.execute(
        """
        SELECT holder FROM lock_events
        WHERE resource_key=? AND action='acquire'
        AND id > COALESCE(
          (SELECT MAX(id) FROM lock_events WHERE resource_key=? AND action='release'), 0
        )
        ORDER BY id DESC LIMIT 1
        """,
        (resource_key, resource_key),
    ).fetchone()
    return row["holder"] if row else None


def current_holder(conn, resource_key: str) -> str | None:
    """出证校验修锁：当前持有者（无则 None）。"""
    return _holder(conn, resource_key)


def begin_guard(conn) -> None:
    """以 SQLite 写事务串行化「查锁—抢锁」窗口，避免双会话同抢成功。

    isolation_level=None 关闭隐式事务，改由 BEGIN IMMEDIATE 显式取得写锁；
    未抢到写锁的会话在 BEGIN 处排队，待胜方提交后再判持有者。
    """
    if conn.isolation_level is not None:
        conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        pass


def try_acquire(conn, resource_key: str, holder: str, reason: str = "") -> bool:
    existing = _holder(conn, resource_key)
    if existing and existing != holder:
        # 争用败方：只登记争用痕，不得占成。
        _log_lock(conn, resource_key, holder, "contend", reason)
        return False
    if existing:
        return True
    _log_lock(conn, resource_key, holder, "acquire", reason)
    return True


def release(conn, resource_key: str, holder: str | None = None) -> None:
    cur = _holder(conn, resource_key)
    if not cur:
        return
    if holder and cur != holder:
        raise HTTPException(409, "仅持有者方可释放")
    _log_lock(conn, resource_key, holder or cur, "release", "")


def contention_stats(conn, resource_key: str | None = None) -> dict:
    q = "SELECT holder, COUNT(*) c FROM lock_events WHERE action='contend'"
    args: list = []
    if resource_key:
        q += " AND resource_key=?"
        args.append(resource_key)
    rows = conn.execute(q + " GROUP BY holder", args).fetchall()
    total = conn.execute(
        "SELECT COUNT(*) c FROM lock_events WHERE action='contend'"
        + (" AND resource_key=?" if resource_key else ""),
        args,
    ).fetchone()["c"]
    return {
        "contend_events": total,
        "contend_by_holder": {r["holder"]: r["c"] for r in rows},
    }


@router.get("")
def list_lock_events(user=Depends(current_user)):
    with connect() as conn:
        return rows_to_list(
            conn.execute("SELECT * FROM lock_events ORDER BY id DESC LIMIT 200").fetchall()
        )


@router.get("/active")
def list_active(user=Depends(current_user)):
    with connect() as conn:
        keys = conn.execute(
            "SELECT DISTINCT resource_key FROM lock_events"
        ).fetchall()
        out = []
        for k in keys:
            h = _holder(conn, k["resource_key"])
            if h:
                out.append({"resource_key": k["resource_key"], "holder": h})
        return out


@router.post("/acquire")
def acquire_lock(body: LockBody, user=Depends(require_roles("assayer", "admin"))):
    with connect() as conn:
        begin_guard(conn)
        ok = try_acquire(conn, body.resource_key, user["username"], body.reason)
        if not ok:
            # 争用痕已登记；败方不得占成。
            holder = current_holder(conn, body.resource_key)
            conn.commit()
            raise HTTPException(409, f"化验台占用中：{holder or '未知'}")
        audit(conn, user["username"], "lock.acquire", body.resource_key, body.reason)
        conn.commit()
        return {"ok": True, "resource_key": body.resource_key}


@router.post("/release")
def release_lock(body: LockBody, user=Depends(require_roles("assayer", "admin"))):
    with connect() as conn:
        release(conn, body.resource_key, user["username"])
        audit(conn, user["username"], "lock.release", body.resource_key, body.reason)
        conn.commit()
        return {"ok": True}