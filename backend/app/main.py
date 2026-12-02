"""FastAPI application for the conditional registration form platform."""
from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import Any

from . import auth, db
from .core import engine as eng
from .core.model import compute_graph, validate_definitions
from .core.seed import HOUSEHOLD_FORM_ID, sample_definition
from .services import forms as forms_svc
from .services import drafts as drafts_svc
from .services import submissions as subs_svc
from .services import bench as bench_svc
from .services import coverage as coverage_svc
from .spa import mount_spa
from . import openapi as openapi_doc

ENGINE_LABEL = "interpreted+compiled-verified"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.get_pool()
    forms_svc.bootstrap_sample()
    yield
    db.close_pool()


app = FastAPI(title="条件登记表平台 API", version="1.0.0", lifespan=lifespan)
openapi_doc.install(app)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class DefinitionBody(BaseModel):
    name: str = Field(default="未命名登记表", max_length=120)
    description: str = Field(default="", max_length=2000)
    definition: dict[str, Any]


class SaveDraftBody(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    definition: dict[str, Any]


class ValidateBody(BaseModel):
    definition: dict[str, Any]


class AnswersBody(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)


class CreateDraftBody(BaseModel):
    versionId: str
    answers: dict[str, Any] = Field(default_factory=dict)
    stash: dict[str, Any] = Field(default_factory=dict)


class SaveDraftStateBody(BaseModel):
    expectedRevision: int
    answers: dict[str, Any] = Field(default_factory=dict)
    stash: dict[str, Any] = Field(default_factory=dict)


class SubmitBody(BaseModel):
    requestNo: str = Field(min_length=1, max_length=64)
    draftRevision: int
    versionId: str | None = None
    answers: dict[str, Any] = Field(default_factory=dict)
    stash: dict[str, Any] = Field(default_factory=dict)


class BenchBody(BaseModel):
    fills: int = Field(default=2000, ge=10, le=20000)


class CoverageBody(BaseModel):
    definition: dict[str, Any] | None = None
    # "exhaustive" | "symbolic" | "both"
    method: str = Field(default="both")
    budget: int = Field(default=20000, ge=50, le=200000)
    execute: bool = Field(default=True)
    name: str = Field(default="覆盖检查", max_length=120)


class SaveRegressionBody(BaseModel):
    definition: dict[str, Any]
    name: str = Field(default="回归集", max_length=120)
    cases: list[dict[str, Any]] = Field(default_factory=list)


@app.get("/api/health")
def health():
    with db.get_pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
    return {"ok": True}


@app.get("/api/accounts")
def accounts():
    return {
        "accounts": [
            {"username": k, "displayName": v["name"], "role": v["role"], "password": v["password"]}
            for k, v in auth.ACCOUNTS.items()
        ]
    }


@app.get("/api/me")
def me(user=Depends(auth.current_user)):
    return user


@app.get("/api/meta")
def meta():
    return {
        "agency": "虚构示例登记处（非真实政务系统）",
        "noticeNo": "XJ-2026-0001",
        "engine": ENGINE_LABEL,
        "sampleFormId": str(HOUSEHOLD_FORM_ID),
    }


# --------------------------------------------------------------------- forms


@app.get("/api/forms")
def list_forms(user=Depends(auth.current_user)):
    return {"forms": forms_svc.list_forms()}


@app.post("/api/forms", status_code=201)
def create_form(body: DefinitionBody, user=Depends(auth.current_user)):
    if user["role"] != "designer":
        raise HTTPException(403, {"code": "role", "message": "仅设计者可创建登记表"})
    errors = validate_definitions(body.definition.get("fields") or [])
    if errors:
        raise HTTPException(422, {"code": "invalid_definition", "errors": errors})
    return forms_svc.create_form(body.name, body.description, body.definition, user["username"])


@app.get("/api/forms/{form_id}")
def get_form(form_id: str, user=Depends(auth.current_user)):
    return forms_svc.get_form(form_id)


@app.put("/api/forms/{form_id}/draft")
def save_form_draft(form_id: str, body: SaveDraftBody, user=Depends(auth.current_user)):
    if user["role"] != "designer":
        raise HTTPException(403, {"code": "role", "message": "仅设计者可编辑登记表"})
    errors = validate_definitions(body.definition.get("fields") or [])
    if errors:
        raise HTTPException(422, {"code": "invalid_definition", "errors": errors})
    return forms_svc.save_draft(form_id, body.name, body.description, body.definition, user["username"])


@app.post("/api/forms/{form_id}/validate")
def validate_form(form_id: str, body: ValidateBody, user=Depends(auth.current_user)):
    fields = body.definition.get("fields") or []
    errors = validate_definitions(fields)
    graph = compute_graph(fields) if fields and not errors else {"deps": {}, "order": []}
    return {"errors": errors, "graph": graph}


@app.post("/api/forms/{form_id}/publish")
def publish_form(form_id: str, user=Depends(auth.current_user)):
    if user["role"] != "designer":
        raise HTTPException(403, {"code": "role", "message": "仅设计者可发布登记表"})
    return forms_svc.publish(form_id, user["username"])


@app.get("/api/forms/{form_id}/versions")
def list_versions(form_id: str, user=Depends(auth.current_user)):
    return {"versions": forms_svc.list_versions(form_id)}


@app.get("/api/versions/{version_id}")
def get_version(version_id: str, user=Depends(auth.current_user)):
    return forms_svc.get_version(version_id)


@app.post("/api/versions/{version_id}/plan/rebuild")
def rebuild_plan(version_id: str, user=Depends(auth.current_user)):
    return forms_svc.rebuild_plan(version_id, user["username"])


@app.post("/api/versions/{version_id}/evaluate")
def evaluate_version(version_id: str, body: AnswersBody, user=Depends(auth.current_user)):
    """Server-side review: returns the effective set for arbitrary answers."""
    version = forms_svc.get_version_raw(version_id)
    plan = forms_svc.get_plan(version_id)
    result = eng.evaluate(version["definition"], body.answers, plan=plan)
    return eng.present_result(version["definition"], result)


@app.post("/api/forms/{form_id}/preview")
def preview_form(form_id: str, body: AnswersBody, user=Depends(auth.current_user)):
    """Design preview evaluates the live draft definition with interpreted semantics."""
    form = forms_svc.get_form_raw(form_id)
    if not form.get("definition"):
        raise HTTPException(404, {"code": "no_definition", "message": "登记表尚无定义"})
    result = eng.evaluate(form["definition"], body.answers, plan=None)
    return eng.present_result(form["definition"], result)


# --------------------------------------------------------------------- drafts


@app.post("/api/drafts", status_code=201)
def create_draft(body: CreateDraftBody, user=Depends(auth.current_user)):
    return drafts_svc.create_draft(body.versionId, body.answers, body.stash, user["username"])


@app.get("/api/drafts/{draft_id}")
def get_draft(draft_id: str, user=Depends(auth.current_user)):
    return drafts_svc.get_draft(draft_id)


@app.put("/api/drafts/{draft_id}")
def save_draft(draft_id: str, body: SaveDraftStateBody, user=Depends(auth.current_user)):
    return drafts_svc.save_draft(draft_id, body.expectedRevision, body.answers, body.stash)


# ---------------------------------------------------------------- submissions


@app.post("/api/drafts/{draft_id}/submit")
def submit_draft(draft_id: str, body: SubmitBody, user=Depends(auth.current_user)):
    return subs_svc.submit(
        draft_id, body.requestNo, body.draftRevision, body.answers, body.stash, user["username"], body.versionId
    )


@app.get("/api/submissions")
def list_submissions(form_id: str | None = Query(default=None), user=Depends(auth.current_user)):
    return {"submissions": subs_svc.list_submissions(form_id)}


@app.get("/api/submissions/{submission_id}")
def get_submission(submission_id: str, user=Depends(auth.current_user)):
    return subs_svc.get_submission(submission_id)


# ------------------------------------------------------------------- bench


@app.post("/api/versions/{version_id}/bench")
def bench(version_id: str, body: BenchBody, user=Depends(auth.current_user)):
    return bench_svc.run_bench(version_id, body.fills)


@app.get("/api/bench")
def bench_history(user=Depends(auth.current_user)):
    return {"runs": bench_svc.list_runs()}


# ---------------------------------------------------------------- coverage


@app.post("/api/forms/{form_id}/coverage")
def run_coverage(form_id: str, body: CoverageBody, user=Depends(auth.current_user)):
    """Bounded test-case generation + coverage check.

    Non-mutating w.r.t. the live form: every executed case runs in an isolated
    throwaway test copy and is flagged ``is_test`` so it stays out of the
    formal submission list.
    """
    if body.method not in ("exhaustive", "symbolic", "both"):
        raise HTTPException(422, {"code": "method", "message": "method 只能是 exhaustive / symbolic / both"})
    # Use the body definition if given, else the live draft definition.
    definition = body.definition or forms_svc.get_form_raw(form_id).get("definition")
    if not definition:
        raise HTTPException(404, {"code": "no_definition", "message": "登记表尚无定义"})
    errors = validate_definitions(definition.get("fields") or [])
    if errors:
        raise HTTPException(422, {"code": "invalid_definition", "errors": errors})
    return coverage_svc.run_coverage(
        body.name, definition, body.method, body.budget, user["username"], execute=body.execute
    )


@app.post("/api/forms/{form_id}/coverage/regressions", status_code=201)
def save_regression(form_id: str, body: SaveRegressionBody, user=Depends(auth.current_user)):
    if user["role"] != "designer":
        raise HTTPException(403, {"code": "role", "message": "仅设计者可保存回归集"})
    return coverage_svc.save_regression(form_id, body.name, body.definition, body.cases, user["username"])


@app.get("/api/forms/{form_id}/coverage/regressions")
def list_regressions(form_id: str, user=Depends(auth.current_user)):
    return {"regressions": coverage_svc.list_regressions(form_id)}


@app.post("/api/coverage/regressions/{regression_id}/rerun")
def rerun_regression(regression_id: str, body: SaveRegressionBody, user=Depends(auth.current_user)):
    """Re-run a saved regression against a supplied (current) definition."""
    return coverage_svc.rerun_regression(regression_id, body.definition, user["username"])


# Optionally serve the built frontend so a single container exposes UI + API.
mount_spa(app)
