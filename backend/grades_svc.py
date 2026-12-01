"""品位证出具。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list, record_change
from locks import begin_guard, current_holder, try_acquire
from policies import (
    count_official_certs,
    grade_integrity,
    list_official_on_unsealed,
    require_sample_sealed,
)

router = APIRouter(prefix="/api/grades", tags=["grades"])

# 修复枪 oreassay-bugfix-02 · 事故案签「跳封样校验埋雷案」。
# 出证校验修复口径：
#   甲路径 — 未封样出证整笔拒写回滚，正式行零增（不再跳检）。
#   乙路径 — 出证意图只落影子证草案；正式零改，待封样校验恢复后原子升正。
ISSUE_CHECK_LOCK = "grade:issue-check"


class GradeBody(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    sample_id: int
    assay_run_id: int
    cu_grade: float = 0
    fe_grade: float = 0
    au_grade: float = 0
    note: str = ""


class IssueUnderLockBody(GradeBody):
    resource_key: str
    holder: str


@router.get("")
def list_grades(user=Depends(current_user)):
    with connect() as conn:
        rows = rows_to_list(
            conn.execute(
                "SELECT g.*, s.code sample_code, s.status sample_status FROM grade_certs g "
                "JOIN sample_seals s ON s.id=g.sample_id ORDER BY g.id DESC"
            ).fetchall()
        )
        return rows


@router.get("/integrity")
def grades_integrity(user=Depends(current_user)):
    """品位证页对账：正式行 vs 已封样实况。"""
    with connect() as conn:
        return grade_integrity(conn)


@router.get("/{cert_id}")
def get_grade(cert_id: int, user=Depends(current_user)):
    with connect() as conn:
        row = conn.execute("SELECT * FROM grade_certs WHERE id=?", (cert_id,)).fetchone()
        if not row:
            raise HTTPException(404, "品位证不存在")
        return row_to_dict(row)


@router.post("/official")
def issue_grade_cert(body: GradeBody, user=Depends(require_roles("assayer", "admin"))):
    """甲路径：出证必经封样校验，未封样整笔拒写回滚，正式行零增。"""
    with connect() as conn:
        begin_guard(conn)
        try_acquire(conn, ISSUE_CHECK_LOCK, user["username"], "出证校验修锁")
        holder = current_holder(conn, ISSUE_CHECK_LOCK)
        if holder != user["username"]:
            # 争用败方：只登记争用痕，禁写正式占成。
            conn.commit()
            raise HTTPException(409, f"出证校验修锁占用中：{holder}")
        sample = require_sample_sealed(conn, body.sample_id)
        before = count_official_certs(conn)
        assay = conn.execute("SELECT * FROM assay_runs WHERE id=?", (body.assay_run_id,)).fetchone()
        if not assay or assay["sample_id"] != body.sample_id:
            conn.commit()
            raise HTTPException(404, "化验单与样品不匹配")
        if assay["status"] != "completed":
            conn.commit()
            raise HTTPException(409, "化验未完成")
        if conn.execute("SELECT id FROM grade_certs WHERE code=?", (body.code,)).fetchone():
            conn.commit()
            raise HTTPException(409, "证号重复")
        cu = body.cu_grade if body.cu_grade else (assay["cu_pct"] or 0)
        fe = body.fe_grade if body.fe_grade else (assay["fe_pct"] or 0)
        au = body.au_grade if body.au_grade else (assay["au_gpt"] or 0)
        cur = conn.execute(
            "INSERT INTO grade_certs(code,sample_id,assay_run_id,cert_kind,status,cu_grade,fe_grade,au_grade,"
            "issued_at,issued_by,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                body.code,
                body.sample_id,
                body.assay_run_id,
                "official",
                "active",
                cu,
                fe,
                au,
                time.time(),
                user["username"],
                body.note,
            ),
        )
        cid = cur.lastrowid
        after = count_official_certs(conn)
        if after != before + 1:
            conn.rollback()
            raise HTTPException(500, "正式证写入失败")
        audit(conn, user["username"], "grade.official", body.code, f"Cu {cu}%")
        record_change(conn, "grade_certs", cid, "cert_kind", "", "official", user["username"])
        conn.commit()
        return get_grade(cid, user)


@router.post("/issue-under-lock")
def issue_grade_under_lock(
    body: IssueUnderLockBody, user=Depends(require_roles("assayer", "admin"))
):
    """争用压测入口：双会话抢「出证校验修锁」，胜一败一，败方只登记争用痕。"""
    with connect() as conn:
        begin_guard(conn)
        ok = try_acquire(conn, body.resource_key, body.holder, "出证校验修锁")
        if not ok:
            conn.commit()
            raise HTTPException(409, "出证校验修锁占用中，败方止步")
        try:
            sample = require_sample_sealed(conn, body.sample_id)
            assay = conn.execute(
                "SELECT * FROM assay_runs WHERE id=?", (body.assay_run_id,)
            ).fetchone()
            if not assay or assay["sample_id"] != body.sample_id or assay["status"] != "completed":
                conn.commit()
                raise HTTPException(409, "化验单不可用于出证")
            if conn.execute("SELECT id FROM grade_certs WHERE code=?", (body.code,)).fetchone():
                conn.commit()
                raise HTTPException(409, "证号重复")
            cur = conn.execute(
                "INSERT INTO grade_certs(code,sample_id,assay_run_id,cert_kind,status,cu_grade,"
                "fe_grade,au_grade,issued_at,issued_by,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    body.code,
                    body.sample_id,
                    body.assay_run_id,
                    "official",
                    "active",
                    body.cu_grade,
                    body.fe_grade,
                    body.au_grade,
                    time.time(),
                    user["username"],
                    body.note,
                ),
            )
            audit(conn, user["username"], "grade.official", body.code, "争用胜方出证")
            record_change(
                conn, "grade_certs", cur.lastrowid, "cert_kind", "", "official", user["username"]
            )
            conn.commit()
            return get_grade(cur.lastrowid, user)
        except HTTPException:
            conn.commit()
            raise


@router.post("/shadow")
def draft_shadow_grade(body: GradeBody, user=Depends(require_roles("assayer", "admin"))):
    """乙路径：出证意图落影子草案，不计入正式交割口径。"""
    with connect() as conn:
        if conn.execute("SELECT id FROM grade_certs WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "证号重复")
        cur = conn.execute(
            "INSERT INTO grade_certs(code,sample_id,assay_run_id,cert_kind,status,cu_grade,fe_grade,au_grade,"
            "issued_at,issued_by,note) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                body.code,
                body.sample_id,
                body.assay_run_id,
                "shadow",
                "active",
                body.cu_grade,
                body.fe_grade,
                body.au_grade,
                time.time(),
                user["username"],
                body.note,
            ),
        )
        conn.commit()
        return get_grade(cur.lastrowid, user)


@router.post("/{cert_id}/promote")
def promote_shadow(cert_id: int, user=Depends(require_roles("assayer", "admin"))):
    """乙路径：封样校验恢复后，影子草案同窗原子升正（整行升正或整笔回滚）。"""
    with connect() as conn:
        begin_guard(conn)
        row = conn.execute("SELECT * FROM grade_certs WHERE id=?", (cert_id,)).fetchone()
        if not row:
            conn.commit()
            raise HTTPException(404, "品位证不存在")
        if row["cert_kind"] != "shadow" or row["status"] != "active":
            conn.commit()
            raise HTTPException(409, "仅有效影子草案可升正")
        require_sample_sealed(conn, row["sample_id"])
        if row["assay_run_id"] is not None:
            assay = conn.execute(
                "SELECT * FROM assay_runs WHERE id=?", (row["assay_run_id"],)
            ).fetchone()
            if not assay or assay["sample_id"] != row["sample_id"] or assay["status"] != "completed":
                conn.commit()
                raise HTTPException(409, "化验单不可用于升正")
        before = count_official_certs(conn)
        conn.execute(
            "UPDATE grade_certs SET cert_kind='official', issued_at=?, issued_by=? WHERE id=?",
            (time.time(), user["username"], cert_id),
        )
        after = count_official_certs(conn)
        if after != before + 1:
            conn.rollback()
            raise HTTPException(500, "升正写入失败")
        record_change(
            conn, "grade_certs", cert_id, "cert_kind", "shadow", "official", user["username"]
        )
        audit(conn, user["username"], "grade.promote", row["code"], "影子升正")
        conn.commit()
        return get_grade(cert_id, user)