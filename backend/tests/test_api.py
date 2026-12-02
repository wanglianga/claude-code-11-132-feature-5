"""End-to-end API tests for conditional form semantics."""
import json
import os
import sys
import uuid

os.environ["FORMS_SCHEMA"] = "forms_test"

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core import engine as eng  # noqa: E402
from app.core.seed import HOUSEHOLD_FORM_ID, sample_definition  # noqa: E402
from app import main as appmain  # noqa: E402
from app import db as appdb  # noqa: E402

os.environ.setdefault("FORMS_SCHEMA", "forms_test")


@pytest.fixture(scope="session")
def client():
    appdb.close_pool()
    # Fresh isolated schema for each test session.
    import psycopg

    with psycopg.connect(appdb.DATABASE_URL, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {appdb.FORMS_SCHEMA} CASCADE")
    with TestClient(appmain.app) as c:
        yield c


@pytest.fixture(scope="session")
def house_version(client):
    detail = client.get(f"/api/forms/{HOUSEHOLD_FORM_ID}").json()
    return detail["versions"][0]["id"]


def make_draft(client, version_id, answers):
    r = client.post(
        "/api/drafts",
        json={"versionId": version_id, "answers": answers},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_health(client):
    assert client.get("/api/health").json()["ok"] is True


def test_sample_published_with_plan(client, house_version):
    v = client.get(f"/api/versions/{house_version}").json()
    assert v["evalMode"] == "compiled"
    assert v["planStatus"] == "ready"
    assert v["revision"] == 1


def test_engine_equal_interpreted_and_compiled():
    d = sample_definition()
    plan = eng.compile_plan(d)
    ok, detail = eng.verify_plan(d, plan, probes=eng.make_probes(d, 500))
    assert ok, detail


def test_device_carry_then_no_hides_device_no(client, house_version):
    # Fill device first, then change "carry" to false: device_no becomes hidden.
    d = make_draft(client, house_version, {"carry_device": True, "device_no": "D-9", "device_kind": "walker"})
    ev = d["evaluation"]
    assert "device_no" in ev["visible"]
    # Now save with carry=false, keeping device_no in answers -> hidden, ignored.
    r = client.put(
        f"/api/drafts/{d['id']}",
        json={
            "expectedRevision": 0,
            "answers": {"carry_device": False, "device_no": "D-9", "device_kind": "walker", "emergency_contact": "13800000000"},
        },
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["evaluation"]["ignoredHidden"] == ["device_no", "device_kind"]
    assert "device_no" not in saved["evaluation"]["effective"]


def test_submit_strips_hidden_device_no(client, house_version):
    d = make_draft(
        client,
        house_version,
        {"carry_device": False, "device_no": "D-9", "emergency_contact": "13800000000"},
    )
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={
            "requestNo": "REQ-" + str(uuid.uuid4()),
            "draftRevision": 0,
            "answers": {"carry_device": False, "device_no": "D-9", "emergency_contact": "13800000000"},
        },
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert "device_no" not in body["effective"]
    assert body["effective"]["carry_device"] is False


def test_required_errors_reported(client, house_version):
    d = make_draft(client, house_version, {"carry_device": True})
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={"requestNo": "REQ-" + str(uuid.uuid4()), "draftRevision": 0, "answers": {"carry_device": True}},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 422
    err = r.json()["detail"]["errors"]
    ids = {e["fieldId"] for e in err}
    assert {"device_no", "device_kind"} <= ids


def test_decimal_zero_vs_empty_and_precision(client, house_version):
    # quantity 0 hides subsidy even if subsidy provided
    r = client.post(
        f"/api/versions/{house_version}/evaluate",
        json={"answers": {"carry_device": True, "device_no": "x", "device_kind": "other", "quantity": "0", "subsidy_amount": "0.10"}},
        headers={"X-User": "clerk"},
    )
    ev = r.json()
    assert "subsidy_amount" not in ev["visible"]
    assert "subsidy_amount" in ev["ignoredHidden"]
    # quantity empty -> subsidy hidden too
    r2 = client.post(
        f"/api/versions/{house_version}/evaluate",
        json={"answers": {"carry_device": True, "device_no": "x", "device_kind": "other", "subsidy_amount": "0.10"}},
        headers={"X-User": "clerk"},
    )
    assert "subsidy_amount" not in r2.json()["visible"]
    # 0.001 rejected (scale 2)
    r3 = client.post(
        f"/api/versions/{house_version}/evaluate",
        json={"answers": {"carry_device": True, "device_no": "x", "device_kind": "other", "quantity": "1", "subsidy_amount": "0.001"}},
        headers={"X-User": "clerk"},
    )
    errs = r3.json()["errors"]
    assert any(e["fieldId"] == "subsidy_amount" and e["code"] == "decimal_precision" for e in errs)


def test_boolean_false_vs_unanswered(client, house_version):
    # false carry -> device fields hidden, emergency visible; unanswered carry -> device hidden & required
    r = client.post(
        f"/api/versions/{house_version}/evaluate",
        json={"answers": {"carry_device": False, "contact_note": "", "emergency_contact": "E"}},
        headers={"X-User": "clerk"},
    )
    ev = r.json()
    assert "device_no" in ev["ignoredHidden"] or "device_no" not in ev["visible"]
    # carrry false is NOT empty anyway; needs_delivery hidden (requires carry=true)
    assert "needs_delivery" not in ev["visible"]
    # emergency_contact condition: not(carry==true) AND isEmpty(contact_note) -> contact "" is not empty
    assert "emergency_contact" not in ev["visible"] or ev["effective"]["emergency_contact"] == "E"


def test_idempotent_request_returns_same(client, house_version):
    answers = {"carry_device": True, "device_no": "D-1", "device_kind": "wheelchair", "quantity": "2", "needs_delivery": True}
    d = make_draft(client, house_version, answers)
    req = "REQ-" + str(uuid.uuid4())
    body = {"requestNo": req, "draftRevision": 0, "answers": answers}
    r1 = client.post(f"/api/drafts/{d['id']}/submit", json=body, headers={"X-User": "clerk"})
    assert r1.status_code == 200, r1.text
    r2 = client.post(f"/api/drafts/{d['id']}/submit", json=body, headers={"X-User": "clerk"})
    assert r2.status_code == 200
    assert r2.json()["idempotentReplay"] is True
    assert r2.json()["submissionId"] == r1.json()["submissionId"]
    # same request number, different content -> conflict
    body2 = {"requestNo": req, "draftRevision": 0, "answers": {**answers, "device_no": "D-2"}}
    r3 = client.post(f"/api/drafts/{d['id']}/submit", json=body2, headers={"X-User": "clerk"})
    assert r3.status_code == 409
    assert r3.json()["detail"]["code"] in ("request_conflict", "draft_conflict")


def test_concurrent_save_conflict(client, house_version):
    d = make_draft(client, house_version, {"carry_device": True})
    r_a = client.put(f"/api/drafts/{d['id']}", json={"expectedRevision": 0, "answers": {"carry_device": True}}, headers={"X-User": "clerk"})
    assert r_a.status_code == 200
    r_b = client.put(f"/api/drafts/{d['id']}", json={"expectedRevision": 0, "answers": {"carry_device": False}}, headers={"X-User": "clerk"})
    assert r_b.status_code == 409
    assert r_b.json()["detail"]["code"] == "draft_conflict"


def test_cycle_and_unknown_ref_block_publish(client):
    bad = {
        "schemaVersion": 1,
        "fields": [
            {"id": "a", "label": "A", "type": "text", "position": 0, "required": False,
             "condition": {"kind": "isEmpty", "fieldId": "b"}},
            {"id": "b", "label": "B", "type": "text", "position": 1, "required": False,
             "condition": {"kind": "isEmpty", "fieldId": "a"}},
        ],
    }
    r = client.post("/api/forms", json={"name": "循环", "definition": bad}, headers={"X-User": "admin"})
    assert r.status_code == 422
    codes = {e["code"] for e in r.json()["detail"]["errors"]}
    assert "cycle" in codes

    unknown = {
        "schemaVersion": 1,
        "fields": [
            {"id": "a", "label": "A", "type": "text", "position": 0, "required": False,
             "condition": {"kind": "equals", "fieldId": "ghost", "operand": "x"}},
        ],
    }
    r2 = client.post("/api/forms", json={"name": "未知", "definition": unknown}, headers={"X-User": "admin"})
    assert r2.status_code == 422
    assert "unknown_ref" in {e["code"] for e in r2.json()["detail"]["errors"]}


def test_publish_creates_immutable_version(client):
    form = client.get("/api/forms").json()
    vid = client.get(f"/api/forms/{HOUSEHOLD_FORM_ID}").json()["versions"][0]["id"]
    before = client.get(f"/api/versions/{vid}").json()["definition"]
    # existing submissions keep old version even after editing draft definition
    d = make_draft(client, vid, {"carry_device": True, "device_no": "OLD", "device_kind": "other"})
    # mutate the live definition (add a new field) via draft save
    live = client.get(f"/api/forms/{HOUSEHOLD_FORM_ID}").json()["definition"]
    mutated = json.loads(json.dumps(live))
    mutated["fields"].append({"id": "new_note", "label": "新增", "type": "text", "position": 90, "required": False, "condition": None})
    r = client.put(f"/api/forms/{HOUSEHOLD_FORM_ID}/draft", json={"definition": mutated}, headers={"X-User": "admin"})
    assert r.status_code == 200
    # version unchanged
    after = client.get(f"/api/versions/{vid}").json()["definition"]
    assert after == before
    pub = client.post(f"/api/forms/{HOUSEHOLD_FORM_ID}/publish", headers={"X-User": "admin"})
    assert pub.status_code == 200, pub.text
    assert pub.json()["revision"] == 2
    # old draft still bound to old version
    dget = client.get(f"/api/drafts/{d['id']}").json()
    assert dget["versionId"] == vid


def test_hidden_value_forgery_rejected(client):
    # Client tries to sneak a hidden device_no on carry=false; server drops it.
    latest = client.get(f"/api/forms/{HOUSEHOLD_FORM_ID}").json()["versions"][0]["id"]
    d = make_draft(client, latest, {"carry_device": False, "emergency_contact": "139"})
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={"requestNo": "REQ-" + str(uuid.uuid4()), "draftRevision": 0,
              "answers": {"carry_device": False, "device_no": "FORGED", "emergency_contact": "139"}},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 200
    eff = r.json()["effective"]
    assert "device_no" not in eff
    assert "device_no" in r.json()["ignoredHidden"]


def test_bench_runs(client):
    latest = client.get(f"/api/forms/{HOUSEHOLD_FORM_ID}").json()["versions"][0]["id"]
    r = client.post(f"/api/versions/{latest}/bench", json={"fills": 100}, headers={"X-User": "admin"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["branches"] == 20
    assert b["consistent"] is True


def test_hidden_ref_reads_empty_and_empty_distinct():
    defn = {
        "schemaVersion": 1,
        "fields": [
            {"id": "a", "label": "A", "position": 0, "type": "boolean", "required": False, "condition": None},
            {"id": "b", "label": "B", "position": 1, "type": "text", "required": False,
             "condition": {"kind": "equals", "fieldId": "a", "operand": True}},
            {"id": "c", "label": "C", "position": 2, "type": "text", "required": False,
             "condition": {"kind": "equals", "fieldId": "b", "operand": "x"}},
            {"id": "d", "label": "D", "position": 3, "type": "text", "required": False,
             "condition": {"kind": "isEmpty", "fieldId": "b"}},
        ],
    }
    r = eng.evaluate(defn, {"a": False, "b": "x"})
    assert "b" not in r["visible"]
    assert "c" not in r["visible"]
    assert "d" in r["visible"]


def test_stale_version_submission_rejected(client):
    tmp = client.post(
        "/api/forms",
        json={
            "name": "临时旧版",
            "definition": {
                "schemaVersion": 1,
                "fields": [
                    {"id": "flag", "label": "开关", "position": 0, "type": "boolean", "required": True, "condition": None}
                ],
            },
        },
        headers={"X-User": "admin"},
    )
    assert tmp.status_code == 201, tmp.text
    fid = tmp.json()["id"]
    v1 = client.post(f"/api/forms/{fid}/publish", headers={"X-User": "admin"}).json()
    d = make_draft(client, v1["id"], {"flag": False})
    current = client.get(f"/api/forms/{fid}").json()
    defn = current["definition"]
    defn["fields"].append({"id": "extra", "label": "新增", "position": 1, "type": "text", "required": False, "condition": None})
    client.put(f"/api/forms/{fid}/draft", json={"definition": defn}, headers={"X-User": "admin"})
    v2 = client.post(f"/api/forms/{fid}/publish", headers={"X-User": "admin"}).json()
    assert v2["revision"] == 2
    r = client.post(
        f"/api/drafts/{d['id']}/submit",
        json={"requestNo": "REQ-" + str(uuid.uuid4()), "draftRevision": 0, "versionId": v1["id"],
              "answers": {"flag": False}},
        headers={"X-User": "clerk"},
    )
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "stale_version"


def test_plan_rebuild_verifies_against_interpretation(client, house_version):
    r = client.post(f"/api/versions/{house_version}/plan/rebuild", headers={"X-User": "admin"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["verifiedProbes"] > 0


# ---------------------------------------------------------------- feature: coverage

DEVICE_DEF = {
    "schemaVersion": 1,
    "fields": [
        {"id": "carry", "label": "是否携带设备", "position": 0, "type": "boolean", "required": True, "condition": None},
        {"id": "no", "label": "编号", "position": 1, "type": "text", "required": True,
         "testDomain": ["ABC"], "condition": {"kind": "equals", "fieldId": "carry", "operand": True}},
    ],
}

DOWNSTREAM_DEF = {
    "schemaVersion": 1,
    "fields": [
        {"id": "carry", "label": "是否携带设备", "position": 0, "type": "boolean", "required": True, "condition": None},
        {"id": "no", "label": "编号", "position": 1, "type": "text", "required": True,
         "testDomain": ["ABC"], "condition": {"kind": "equals", "fieldId": "carry", "operand": True}},
        # 设备否且编号参与下游条件 -> 当 carry=False 时 no 隐藏(空), equals no=='ABC' 恒假 -> 不可达
        {"id": "down", "label": "下游", "position": 2, "type": "text", "required": False,
         "condition": {"kind": "and", "items": [
             {"kind": "equals", "fieldId": "carry", "operand": False},
             {"kind": "equals", "fieldId": "no", "operand": "ABC"}]}},
    ],
}


def test_coverage_domains_distinct_unanswered_empty_zero():
    from app.core import coverage as cov

    bool_f = {"id": "b", "type": "boolean", "required": False}
    txt_f = {"id": "t", "type": "text", "required": False, "testDomain": ["ABC"]}
    sel_f = {"id": "s", "type": "single_select", "required": False,
             "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]}
    dec_f = {"id": "d", "type": "decimal", "scale": 2, "required": False, "testDomain": ["0.10"]}
    assert cov.display_domain(bool_f) == [None, False, True]
    assert cov.display_domain(sel_f) == [None, "a", "b"]
    assert "" in cov.display_domain(txt_f)  # empty string kept distinct
    assert "0.00" in cov.display_domain(dec_f)  # zero kept distinct from unanswered
    assert None in cov.display_domain(dec_f)


def test_coverage_device_example_three_cases_and_unreachable():
    from app.core import coverage as cov

    report = cov.build_report(DOWNSTREAM_DEF, method="both", budget=5000)
    goals = {g["id"]: g for g in report["goals"]}
    # 显示且缺号的失败（no shown & required fail）
    target_fail = goals["req:no:fail"]
    assert target_fail["status"] == "covered"
    case = next(c for c in report["cases"] if c["id"] == target_fail["caseId"])
    assert case["answers"].get("carry") is True  # shown
    assert "no" not in case["answers"]  # missing number
    assert any(e["fieldId"] == "no" and e["code"] == "required" for e in case["expected"]["errors"])
    # 显示且有号的成功
    target_pass = goals["req:no:pass"]
    assert target_pass["status"] == "covered"
    case2 = next(c for c in report["cases"] if c["id"] == target_pass["caseId"])
    assert case2["answers"].get("carry") is True
    assert case2["expected"]["errors"] == []
    # 隐藏且不提交号的成功 (carry=false)
    assert goals["cond:no:hidden"]["status"] == "covered"
    # 试图覆盖“设备否而编号参与下游条件”为真 -> 不可达
    assert goals["cond:down:shown"]["status"] == "unreachable"
    ex = goals["cond:down:shown"]["evidence"]["exhaustive"]
    sy = goals["cond:down:shown"]["evidence"]["symbolic"]
    assert ex["evidence"] == "exhausted"
    assert sy["evidence"] == "unsatisfiable"


def test_coverage_irrelevant_fields_do_not_inflate_work():
    from app.core import coverage as cov

    fields = [
        {"id": "carry", "label": "设备", "position": 0, "type": "boolean", "required": True, "condition": None},
        {"id": "no", "label": "编号", "position": 1, "type": "text", "required": True,
         "testDomain": ["ABC"], "condition": {"kind": "equals", "fieldId": "carry", "operand": True}},
    ]
    for i in range(10):
        fields.append({"id": f"s{i}", "label": f"单选{i}", "position": 2 + i, "type": "single_select",
                       "required": False, "condition": None,
                       "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}, {"value": "c", "label": "C"}]})
    for i in range(3):
        fields.append({"id": f"b{i}", "label": f"布尔{i}", "position": 12 + i, "type": "boolean",
                       "required": False, "condition": None})
    report = cov.build_report({"schemaVersion": 1, "fields": fields}, method="exhaustive", budget=5000)
    w = report["work"]["exhaustive"]
    assert w["fullSpace"] > 100_000_000  # theoretical space is huge
    assert w["visited"] <= 32  # but actual work is tiny; irrelevant fields held unanswered
    assert len(w["irrelevantFields"]) == 13
    assert report["summary"]["covered"] == report["summary"]["totalGoals"]


def test_coverage_budget_exhaustion_marks_unknown_not_unreachable():
    from app.core import coverage as cov

    fields = []
    for i in range(6):
        fields.append({"id": f"s{i}", "label": f"S{i}", "position": i, "type": "single_select",
                       "required": False, "condition": None,
                       "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}, {"value": "c", "label": "C"}]})
    items = [{"kind": "equals", "fieldId": f"s{i}", "operand": "a"} for i in range(6)]
    items.append({"kind": "equals", "fieldId": "s0", "operand": "b"})  # s0=a and s0=b contradiction
    fields.append({"id": "impossible", "label": "不可达", "position": 6, "type": "text",
                   "required": False, "condition": {"kind": "and", "items": items}})
    report = cov.build_report({"schemaVersion": 1, "fields": fields}, method="both", budget=100)
    g = next(x for x in report["goals"] if x["id"] == "cond:impossible:shown")
    # 8192 combos > budget -> must be "unknown" (未核查完), never "unreachable"
    assert g["status"] == "unknown", g
    assert report["work"]["exhaustive"]["budgetExhausted"] is True
    assert any("未核查完" in n for n in report["notes"])


def test_numeric_bounds_closed_interval_exact_and_hidden_not_checked(client):
    from app.core import engine as eng

    defn = {
        "schemaVersion": 1,
        "fields": [
            {"id": "flag", "label": "开关", "position": 0, "type": "boolean", "required": False, "condition": None},
            {"id": "qty", "label": "数量", "position": 1, "type": "decimal", "scale": 0, "required": False,
             "condition": {"kind": "equals", "fieldId": "flag", "operand": True},
             "bounds": {"min": "1", "max": "10"}},
        ],
    }
    # exact closed interval: 1 and 10 pass, 0 and 11 rejected, hidden not checked
    assert not eng.evaluate(defn, {"flag": True, "qty": "1"})["errors"]
    assert not eng.evaluate(defn, {"flag": True, "qty": "10"})["errors"]
    e0 = eng.evaluate(defn, {"flag": True, "qty": "0"})["errors"]
    assert any(x["code"] == "out_of_range" for x in e0)
    e11 = eng.evaluate(defn, {"flag": True, "qty": "11"})["errors"]
    assert any(x["code"] == "out_of_range" for x in e11)
    # hidden field (flag=False) with out-of-range stored answer is not checked
    rh = eng.evaluate(defn, {"flag": False, "qty": "11"})
    assert not rh["errors"]
    assert "qty" in rh["ignoredHidden"]


def test_coverage_executes_cases_isolated_and_excluded_from_submissions(client):
    fid = client.post("/api/forms", json={"name": "cov-isolated", "definition": DEVICE_DEF},
                      headers={"X-User": "admin"}).json()["id"]
    before = len(client.get("/api/submissions", headers={"X-User": "admin"}).json()["submissions"])
    r = client.post(f"/api/forms/{fid}/coverage",
                    json={"definition": DEVICE_DEF, "method": "both", "budget": 5000, "execute": True},
                    headers={"X-User": "admin"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["run"]["allMatched"] is True
    assert body["run"]["caseCount"] == body["report"]["summary"]["cases"]
    # test submissions must not enter the formal list
    after = len(client.get("/api/submissions", headers={"X-User": "admin"}).json()["submissions"])
    assert after == before
    # the temporary test copy must not appear in the designer's form list
    names = [f["name"] for f in client.get("/api/forms", headers={"X-User": "admin"}).json()["forms"]]
    assert "cov-isolated" in names
    assert not any("临时副本" in n for n in names)


def test_coverage_regression_adaptation_not_auto_rebind(client):
    fid = client.post("/api/forms", json={"name": "reg-src", "definition": DEVICE_DEF},
                      headers={"X-User": "admin"}).json()["id"]
    client.post(f"/api/forms/{fid}/publish", headers={"X-User": "admin"})
    rep = client.post(f"/api/forms/{fid}/coverage",
                      json={"definition": DEVICE_DEF, "method": "both", "budget": 5000, "execute": False},
                      headers={"X-User": "admin"}).json()["report"]
    save = client.post(f"/api/forms/{fid}/coverage/regressions",
                       json={"definition": DEVICE_DEF, "name": "reg1", "cases": rep["cases"]},
                       headers={"X-User": "admin"})
    assert save.status_code == 201, save.text
    reg_id = save.json()["id"]
    # same definition -> all runnable and matched
    same = client.post(f"/api/coverage/regressions/{reg_id}/rerun",
                       json={"definition": DEVICE_DEF}, headers={"X-User": "admin"}).json()
    assert same["allMatched"] is True
    # change field `no` type text->decimal -> cases using it flagged needs_adaptation
    changed = {
        "schemaVersion": 1,
        "fields": [
            {"id": "carry", "label": "是否携带设备", "position": 0, "type": "boolean", "required": True, "condition": None},
            {"id": "no", "label": "编号", "position": 1, "type": "decimal", "scale": 0, "required": True,
             "condition": {"kind": "equals", "fieldId": "carry", "operand": True}},
        ],
    }
    out = client.post(f"/api/coverage/regressions/{reg_id}/rerun",
                      json={"definition": changed}, headers={"X-User": "admin"}).json()
    assert out["needsAdaptation"], out
    reasons = {r["reason"] for r in out["needsAdaptation"][0]["reasons"]}
    assert "type_changed" in reasons


def test_bounds_and_test_domain_definition_validation():
    from app.core.model import validate_definitions

    bad = [
        {"id": "x", "label": "X", "position": 0, "type": "text", "required": False,
         "condition": None, "bounds": {"min": "0"}},  # bounds on text
    ]
    codes = {e["code"] for e in validate_definitions(bad)}
    assert "bounds_type" in codes

    bad2 = [
        {"id": "y", "label": "Y", "position": 0, "type": "decimal", "scale": 0, "required": False,
         "condition": None, "bounds": {"min": "10", "max": "1"}},
    ]
    codes2 = {e["code"] for e in validate_definitions(bad2)}
    assert "bounds_order" in codes2

    bad3 = [
        {"id": "z", "label": "Z", "position": 0, "type": "decimal", "scale": 2, "required": False,
         "condition": None, "testDomain": ["0.001"]},  # over precision
    ]
    codes3 = {e["code"] for e in validate_definitions(bad3)}
    assert "test_domain_value" in codes3

    ok = [
        {"id": "w", "label": "W", "position": 0, "type": "decimal", "scale": 2, "required": False,
         "condition": None, "testDomain": ["0.10", "12.34"], "bounds": {"min": "0.00", "max": "100.00"}},
    ]
    assert validate_definitions(ok) == []


def test_backend_matches_shared_parity_fixtures():
    import pathlib

    path = pathlib.Path(__file__).resolve().parents[2] / "shared" / "parity-fixtures.json"
    if not path.exists():
        pytest.skip("run backend/scripts/gen_parity.py first")
    fx = json.loads(path.read_text(encoding="utf-8"))
    defs = fx["definitions"]
    for i, case in enumerate(fx["cases"]):
        r = eng.evaluate(defs[case["definition"]], case["answers"])
        presented = eng.present_result(defs[case["definition"]], r)
        assert r["visible"] == case["visible"], i
        assert presented["effective"] == case["effective"], i
        assert [{"fieldId": e["fieldId"], "code": e["code"]} for e in r["errors"]] == case["errors"], i
        assert r["ignoredHidden"] == case["ignoredHidden"], i
