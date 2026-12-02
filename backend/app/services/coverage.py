"""Coverage orchestration: run bounded case generation against a definition,
execute each case through an isolated fill session + real server validation,
and persist / re-evaluate regression sets.

Isolation guarantees:
* Every case gets its own fresh draft bound to a temporarily published
  *test copy* of the definition, so the live form's version and formal
  submission history are never touched.
* The test copy's version and every test submission are flagged ``is_test``;
  test submissions never appear in the formal submission list.
* Hidden fields are supplied only as unanswered.  Local draft stash is never
  fed to the server, so an invisible answer can never manufacture a reachable
  branch.
"""
from __future__ import annotations

import copy
import json
import time
import uuid

from fastapi import HTTPException

from ..core import coverage as cov
from ..core import engine as eng
from ..core.model import validate_definitions
from ..db import get_pool
from . import drafts as drafts_svc
from . import forms as forms_svc
from . import submissions as subs_svc

TEST_PREFIX = "COVTEST-"


def _one(cur):
    cols = [d[0] for d in cur.description]
    row = cur.fetchone()
    return dict(zip(cols, row)) if row else None


def _publish_test_copy(name: str, definition: dict, username: str) -> tuple[str, str]:
    """Create a throwaway form row + published version for isolated filling.

    Returns (form_id, version_id).  The form and version carry ``is_test`` so
    they are distinguishable from real design artifacts.
    """
    errors = validate_definitions(definition.get("fields") or [])
    if errors:
        raise HTTPException(422, {"code": "invalid_definition", "errors": errors})
    fid = uuid.uuid4()
    vid = uuid.uuid4()
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO form_definition (id,name,description,definition,revision,status,updated_by,is_test) "
                "VALUES (%s,%s,%s,%s,1,'published',%s,true)",
                (str(fid), name, "覆盖检查临时副本（不写入正式记录）",
                 json.dumps(definition, ensure_ascii=False), username),
            )
            cur.execute(
                "INSERT INTO form_version (id,form_id,revision,definition,definition_hash,published_engine,created_by) "
                "VALUES (%s,%s,1,%s,%s,'compiled',%s)",
                (str(vid), str(fid), json.dumps(definition, ensure_ascii=False),
                 eng.definition_hash(definition), username),
            )
        conn.commit()
    return str(fid), str(vid)


def _cleanup_test_copy(form_id: str):
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM form_definition WHERE id=%s AND is_test = true", (form_id,))
        conn.commit()


def _run_case(version_id: str, definition: dict, case: dict, username: str) -> dict:
    """Fill a case in an isolated draft and call the real server submission path."""
    answers = case.get("answers", {}) or {}
    d = drafts_svc.create_draft(version_id, answers, {}, username)
    req = TEST_PREFIX + uuid.uuid4().hex[:16]
    result = {"caseId": case["id"], "requestNo": req, "answers": answers}
    try:
        sub = subs_svc.submit(
            d["id"], req, 0, answers, {}, username, version_id, is_test=True
        )
        accepted = True
        server_effective = sub["effective"]
        server_errors = []
    except HTTPException as exc:
        if exc.status_code != 422:
            raise
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        accepted = False
        server_effective = detail.get("effective", {})
        server_errors = [{"fieldId": e["fieldId"], "code": e["code"]} for e in detail.get("errors", [])]
    actual = {
        "visible": list(server_effective.keys()),
        "effective": server_effective,
        "errors": server_errors,
    }
    expected = case.get("expected", {})
    same = (
        actual["visible"] == expected.get("visible")
        and actual["effective"] == expected.get("effective")
        and actual["errors"] == expected.get("errors")
    )
    result.update({
        "accepted": accepted,
        "serverEffective": server_effective,
        "serverErrors": server_errors,
        "matched": same,
        "diff": [] if same else cov.localize_diff(definition, expected, actual),
    })
    return result


def run_coverage(name: str, definition: dict, method: str, budget: int, username: str, execute: bool = True) -> dict:
    report = cov.build_report(definition, method=method, budget=budget)

    if not execute:
        return {"report": report, "run": None}

    form_id, version_id = _publish_test_copy(name or "覆盖检查", definition, username)
    t0 = time.perf_counter()
    try:
        runs = [_run_case(version_id, definition, c, username) for c in report["cases"]]
    finally:
        _cleanup_test_copy(form_id)
    duration_ms = (time.perf_counter() - t0) * 1000

    accepted = sum(1 for r in runs if r["accepted"])
    matched = sum(1 for r in runs if r["matched"])
    mismatched = [r for r in runs if not r["matched"]]
    return {
        "report": report,
        "run": {
            "versionId": version_id,
            "isTest": True,
            "caseCount": len(runs),
            "accepted": accepted,
            "matched": matched,
            "mismatched": len(mismatched),
            "durationMs": round(duration_ms, 2),
            "cases": runs,
            "allMatched": len(mismatched) == 0,
            "note": "所有用例在临时测试版本中隔离运行并通过真实服务端校验；测试记录 is_test=true，不进正式提交列表。",
        },
    }


# ---------------------------------------------------------------- regressions


def _fingerprint_field(field: dict) -> dict:
    return cov.field_fingerprint(field)


def save_regression(form_id: str, name: str, definition: dict, cases: list, username: str) -> dict:
    form = forms_svc.get_form_raw(form_id)
    latest = forms_svc.latest_published_version(form_id)
    if not latest:
        raise HTTPException(422, {"code": "no_version", "message": "尚无已发布版本，无法保存回归集"})
    fp = {f["id"]: _fingerprint_field(f) for f in definition.get("fields") or []}
    # Normalize each case: freeze the answers plus the fingerprint of the
    # referenced fields at save time, so later edits can be detected precisely.
    stored_cases = []
    for c in cases:
        answers = c.get("answers", {}) or {}
        ref_fp = {fid: fp.get(fid) for fid in answers.keys() if fid in fp}
        stored_cases.append({
            "id": c.get("id"),
            "answers": answers,
            "expected": c.get("expected"),
            "fingerprint": ref_fp,
        })
    rid = uuid.uuid4()
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO coverage_regression (id,form_id,version_id,name,definition_fingerprint,cases,created_by) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (str(rid), form_id, latest["id"], name or "回归集",
                 json.dumps(fp, ensure_ascii=False), json.dumps(stored_cases, ensure_ascii=False), username),
            )
        conn.commit()
    return get_regression(str(rid))


def list_regressions(form_id: str) -> list:
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, name, version_id, created_by, created_at, cases FROM coverage_regression "
                "WHERE form_id=%s ORDER BY created_at DESC",
                (form_id,),
            )
            rows = cur.fetchall()
            cols = [d[0] for d in cur.description]
    out = []
    for r in rows:
        d = dict(zip(cols, r))
        d["id"] = str(d["id"])
        d["versionId"] = str(d["version_id"])
        d["createdAt"] = str(d["created_at"])
        d["caseCount"] = len(d["cases"] or [])
        d.pop("cases")
        out.append(d)
    return out


def _load_regression(rid: str) -> dict:
    try:
        uuid.UUID(rid)
    except ValueError:
        raise HTTPException(404, {"code": "not_found", "message": "回归集不存在"})
    with get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, form_id, version_id, name, definition_fingerprint, cases, created_by, created_at "
                "FROM coverage_regression WHERE id=%s",
                (rid,),
            )
            row = _one(cur)
    if not row:
        raise HTTPException(404, {"code": "not_found", "message": "回归集不存在"})
    row["id"] = str(row["id"])
    row["formId"] = str(row["form_id"])
    row["versionId"] = str(row["version_id"])
    row["createdAt"] = str(row["created_at"])
    return row


def get_regression(rid: str) -> dict:
    return _load_regression(rid)


def rerun_regression(rid: str, definition: dict, username: str) -> dict:
    """Re-run a saved regression against the *current* definition.

    Each case is first checked for adaptation: if a referenced field was
    deleted or changed type / scale / used option, the case is flagged
    ``needs_adaptation`` and is NOT auto-rebound to a same-named field.
    """
    reg = _load_regression(rid)
    current_fp = {f["id"]: _fingerprint_field(f) for f in definition.get("fields") or []}
    cases = reg["cases"] or []
    statuses = []
    runnable = []
    for c in cases:
        st = cov.adaptation_status(c, current_fp)
        statuses.append({"caseId": c.get("id"), **st})
        if not st["needsAdaptation"]:
            runnable.append(c)

    results = []
    if runnable:
        form_id, version_id = _publish_test_copy(reg["name"] or "回归解释", definition, username)
        try:
            for c in runnable:
                results.append(_run_case(version_id, definition, c, username))
        finally:
            _cleanup_test_copy(form_id)

    need_adapt = [s for s in statuses if s["needsAdaptation"]]
    return {
        "regressionId": reg["id"],
        "name": reg["name"],
        "totalCases": len(cases),
        "runnableCases": len(runnable),
        "needsAdaptation": need_adapt,
        "allMatched": all(r["matched"] for r in results) if results else True,
        "mismatched": [r for r in results if not r["matched"]],
        "results": results,
        "note": "字段类型/选项/删除变化后旧用例标记待适配，不按同名字段自动接续。",
    }
