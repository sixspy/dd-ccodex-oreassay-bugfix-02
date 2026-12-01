"""审计日志只读与出证校验对账。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from auth import current_user
from db import connect, rows_to_list
from locks import contention_stats
from policies import grade_integrity

router = APIRouter(prefix="/api/audit", tags=["audit"])


@router.get("/reconcile")
def reconcile(user=Depends(current_user)):
    """修链乙同窗回滚对账：出证校验修复口径 + 争用痕联查账实。"""
    with connect() as conn:
        integrity = grade_integrity(conn)
        return {
            **integrity,
            "contention": contention_stats(conn, "grade:issue-check"),
        }


@router.get("")
def list_audit(
    user=Depends(current_user),
    action: str | None = Query(None),
    limit: int = Query(200, le=500),
):
    with connect() as conn:
        q = "SELECT * FROM audit_logs WHERE 1=1"
        args: list = []
        if action:
            q += " AND action LIKE ?"
            args.append(f"%{action}%")
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return rows_to_list(conn.execute(q, args).fetchall())