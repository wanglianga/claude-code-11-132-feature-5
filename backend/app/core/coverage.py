"""Bounded test-case generation and coverage checking for a form definition.

The tool proves only what can happen *inside the finite test domains the
designer declares*; it never claims coverage of arbitrary inputs.

Declared finite domains
-----------------------
* boolean       -> unanswered, false, true                     (intrinsic)
* single_select -> unanswered, one value per declared option    (intrinsic)
* decimal       -> unanswered, 0, declared ``testDomain`` values, and values
                   derived from any declared closed-interval ``bounds``
                   (bound endpoints and one ULP either side)
* text          -> unanswered, empty string "", declared ``testDomain`` strings

Unanswered (``None``), the empty string ``""`` and decimal ``0`` are kept
distinct exactly as the parent engine distinguishes them.

Live goals derived from the definition
--------------------------------------
* every display condition's true (shown) and false (hidden) outcome;
* every required field's pass and fail;
* every declared numeric bound's two sides (within vs below-min / above-max).

Two generation strategies
-------------------------
* ``exhaustive`` enumerates the full Cartesian product of the *relevant*
  field domains, evaluating each assignment with the parent engine and
  stripping values that turn out hidden (so an invisible answer can never
  manufacture a reachable condition).  Irrelevant fields (not referenced by
  any condition and not a goal target) are held unanswered, so the recorded
  combination count reflects actual work rather than the theoretical space.
* ``symbolic`` solves each goal directly: it walks only the target's ancestor
  fields in topological order (display dependencies), collapses domain values
  that every leaf condition on the path treats identically (equivalent
  assignments), and compares decimals as exact fixed-point minor units.

Both strategies only label a goal *unreachable* when the search space was
fully exhausted / the constraint search provably completed.  Running out of
budget yields ``unknown`` with the uncovered scope, never a dead branch.
"""
from __future__ import annotations

import hashlib
import itertools
import json
from typing import Any, Callable

from . import engine as eng
from .decimal_util import format_minor, parse_decimal_to_minor
from .model import _refs, compute_graph, field_bounds

DEFAULT_BUDGET = 20000


# ---------------------------------------------------------------- domains


def _canon_dedup(values: list) -> list:
    out: list = []
    seen = set()
    for v in values:
        key = (type(v).__name__, v)
        if key in seen:
            continue
        seen.add(key)
        out.append(v)
    return out


def field_domain(field: dict) -> list:
    """Return the canonical finite test domain of a field as a list.

    ``None`` is unanswered.  Text values are strings ("" is the empty string),
    booleans are True/False, single-selects are option values, and decimals are
    integer minor units at the field's declared scale.
    """
    t = field.get("type")
    fid = field.get("id")
    vals: list = [None]
    if t == "boolean":
        vals += [False, True]
    elif t == "single_select":
        vals += [o["value"] for o in field.get("options") or []]
    elif t == "text":
        vals.append("")
        for v in field.get("testDomain") or []:
            if isinstance(v, str):
                vals.append(v)
    elif t == "decimal":
        scale = field.get("scale", 0)
        vals.append(0)
        for v in field.get("testDomain") or []:
            try:
                vals.append(parse_decimal_to_minor(v, scale))
            except ValueError:
                pass
        lo, hi = field_bounds(field)
        for b in (lo, hi):
            if b is not None:
                vals.extend([b, b - 1, b + 1])
    return _canon_dedup(vals)


def display_domain(field: dict) -> list:
    """Human/JSON friendly rendition of :func:`field_domain`."""
    out = []
    for v in field_domain(field):
        if v is None:
            out.append(None)
        elif field.get("type") == "decimal":
            out.append(format_minor(v, field.get("scale", 0)))
        else:
            out.append(v)
    return out


def _to_raw(definition: dict, canon: dict) -> dict:
    fbd = {f["id"]: f for f in definition.get("fields") or []}
    out = {}
    for fid, v in canon.items():
        if v is None:
            continue
        f = fbd.get(fid)
        if not f:
            continue
        if f.get("type") == "decimal":
            out[fid] = format_minor(v, f.get("scale", 0))
        else:
            out[fid] = v
    return out


def fill_and_eval(definition: dict, canon: dict) -> tuple[dict, dict]:
    """Evaluate a canonical assignment, strip hidden values, re-evaluate.

    Returns ``(fillable_raw_answers, engine_result)``.  Only values for fields
    that are actually visible survive; hidden fields become unanswered.  The
    second evaluation is authoritative (identical to the first because hidden
    fields already read as empty).
    """
    raw = _to_raw(definition, canon)
    r1 = eng.evaluate(definition, raw)
    vis = set(r1["visible"])
    # Fast path: if every supplied value was visible, nothing needs stripping.
    if all(fid in vis for fid in raw):
        return {fid: raw[fid] for fid in raw if raw.get(fid) is not None}, r1
    fillable = {fid: raw[fid] for fid in vis if raw.get(fid) is not None}
    r2 = eng.evaluate(definition, fillable)
    return fillable, r2


# ---------------------------------------------------------------- goals


def _bound_label(field: dict) -> str:
    lo, hi = field_bounds(field)
    scale = field.get("scale", 0)
    lom = format_minor(lo, scale) if lo is not None else "-∞"
    him = format_minor(hi, scale) if hi is not None else "+∞"
    return f"[{lom}, {him}]"


def build_goals(definition: dict) -> list[dict]:
    goals: list[dict] = []
    for f in definition.get("fields") or []:
        fid = f["id"]
        label = f.get("label", fid)
        if f.get("condition") is not None:
            goals.append({"id": f"cond:{fid}:shown", "kind": "condition", "fieldId": fid,
                          "expect": "shown", "label": f"{label} 显示（条件为真）"})
            goals.append({"id": f"cond:{fid}:hidden", "kind": "condition", "fieldId": fid,
                          "expect": "hidden", "label": f"{label} 隐藏（条件为假）"})
        if f.get("required"):
            goals.append({"id": f"req:{fid}:pass", "kind": "required", "fieldId": fid,
                          "expect": "pass", "label": f"{label} 必填通过"})
            goals.append({"id": f"req:{fid}:fail", "kind": "required", "fieldId": fid,
                          "expect": "fail", "label": f"{label} 必填失败"})
        lo, hi = field_bounds(f)
        if lo is not None or hi is not None:
            goals.append({"id": f"bound:{fid}:within", "kind": "bound", "fieldId": fid,
                          "side": "within", "label": f"{label} 落在 {_bound_label(f)}"})
        if lo is not None:
            goals.append({"id": f"bound:{fid}:below-min", "kind": "bound", "fieldId": fid,
                          "side": "below-min", "label": f"{label} 低于下界 {format_minor(lo, f.get('scale', 0))}"})
        if hi is not None:
            goals.append({"id": f"bound:{fid}:above-max", "kind": "bound", "fieldId": fid,
                          "side": "above-max", "label": f"{label} 高于上界 {format_minor(hi, f.get('scale', 0))}"})
    return goals


def goal_satisfied(definition: dict, goal: dict, res: dict) -> bool:
    fbd = {f["id"]: f for f in definition.get("fields") or []}
    fid = goal["fieldId"]
    f = fbd.get(fid)
    if not f:
        return False
    vis = fid in res["visible"]
    eff = res["effective"]
    kind = goal["kind"]
    if kind == "condition":
        return vis if goal["expect"] == "shown" else (not vis)
    if not vis:
        return False
    answered = eff.get(fid) is not None
    if kind == "required":
        return answered if goal["expect"] == "pass" else (not answered)
    if kind == "bound":
        v = eff.get(fid)
        if v is None:
            return False
        lo, hi = field_bounds(f)
        side = goal["side"]
        if side == "within":
            return (lo is None or v >= lo) and (hi is None or v <= hi)
        if side == "below-min":
            return lo is not None and v < lo
        if side == "above-max":
            return hi is not None and v > hi
    return False


# ---------------------------------------------------------------- relevant set


def _referenced_ids(definition: dict) -> set:
    refs: set = set()
    for f in definition.get("fields") or []:
        _refs(f.get("condition"), refs)
    return refs


def relevant_fields(definition: dict) -> set:
    """Fields whose value can influence a goal.

    Referenced fields drive visibility; conditional fields are condition
    targets; required fields are required goals; bounded decimals are bound
    goals.  Everything else can be held unanswered without losing coverage.
    """
    fields = definition.get("fields") or []
    fbd = {f["id"]: f for f in fields}
    relevant = set(_referenced_ids(definition))
    for f in fields:
        lo, hi = field_bounds(f)
        if f.get("condition") is not None or f.get("required") or lo is not None or hi is not None:
            relevant.add(f["id"])
    return {r for r in relevant if r in fbd}


def _ancestors(definition: dict, fid: str) -> set:
    deps = compute_graph(definition.get("fields") or [])["deps"]
    seen: set = set()
    stack = list(deps.get(fid, []))
    while stack:
        x = stack.pop()
        if x in seen:
            continue
        seen.add(x)
        stack.extend(deps.get(x, []))
    return seen


# ---------------------------------------------------------------- completion


def _safe_fill_value(field: dict) -> list:
    """Candidate values for filling a visible required field without breaking
    bounds and without changing its emptiness semantics unexpectedly.

    For text, non-empty strings are preferred so a "success" witness is a
    genuinely filled value rather than the empty string (which is still a
    domain member but reads as "missing" to a human); "" is kept as a fallback.
    """
    vals = []
    lo, hi = field_bounds(field)
    for v in field_domain(field):
        if v is None:
            continue
        if field.get("type") == "decimal":
            if (lo is not None and v < lo) or (hi is not None and v > hi):
                continue
        vals.append(v)
    if field.get("type") == "text":
        vals = [v for v in vals if v != ""] + [v for v in vals if v == ""]
    return vals


def complete_assignment(definition: dict, canon: dict, goal: dict) -> dict:
    """Best-effort fill of other visible required fields so a success witness
    is a genuine clean submission (no unrelated required errors).

    Only values that leave the visible set unchanged and add no errors are
    accepted, so completion can never fabricate a different branch.
    """
    fbd = {f["id"]: f for f in definition.get("fields") or []}
    cur = dict(canon)
    for _ in range(4):
        _raw, res = fill_and_eval(definition, cur)
        vis = set(res["visible"])
        changed = False
        for fid in vis:
            f = fbd[fid]
            if res["effective"].get(fid) is not None:
                continue
            if not f.get("required"):
                continue
            if goal.get("kind") == "required" and goal["fieldId"] == fid and goal.get("expect") == "fail":
                continue
            for v in _safe_fill_value(f):
                trial = dict(cur)
                trial[fid] = v
                _traw, tres = fill_and_eval(definition, trial)
                if set(tres["visible"]) != vis:
                    continue
                if len(tres["errors"]) > len(res["errors"]):
                    continue
                cur = trial
                changed = True
                break
        if not changed:
            break
    return cur


# ---------------------------------------------------------------- exhaustive


def run_exhaustive(definition: dict, budget: int = DEFAULT_BUDGET) -> dict:
    fields = definition.get("fields") or []
    fbd = {f["id"]: f for f in fields}
    goals = build_goals(definition)
    relevant = relevant_fields(definition)
    order = [fid for fid in compute_graph(fields)["order"] if fid in relevant]
    domains = {fid: field_domain(fbd[fid]) for fid in order}

    full_space = 1
    for f in fields:
        full_space *= len(field_domain(f))
    enum_space = 1
    for fid in order:
        enum_space *= len(domains[fid])

    witnesses: dict[str, dict] = {}
    visited = 0
    exhausted = True
    for combo in itertools.product(*(domains[fid] for fid in order)) if order else [()]:
        if visited >= budget:
            exhausted = False
            break
        if len(witnesses) == len(goals):
            break
        canon = {fid: combo[i] for i, fid in enumerate(order)} if order else {}
        _raw, res = fill_and_eval(definition, canon)
        visited += 1
        for g in goals:
            if g["id"] in witnesses:
                continue
            if goal_satisfied(definition, g, res):
                witnesses[g["id"]] = dict(canon)

    return {
        "definition": definition,
        "method": "exhaustive",
        "goals": goals,
        "witnesses": witnesses,
        "work": {
            "fullSpace": full_space,
            "enumeratedSpace": enum_space,
            "visited": visited,
            "relevantFields": order,
            "irrelevantFields": sorted(set(fbd) - relevant),
            "budget": budget,
            "budgetExhausted": not exhausted,
        },
        "enumerationComplete": exhausted,
    }


# ---------------------------------------------------------------- symbolic


def _collect_leaves(definition: dict):
    """Yield (owner_field_id, leaf_expr) for every leaf condition."""
    out = []
    for f in definition.get("fields") or []:

        def walk(c, owner):
            if not c:
                return
            k = c.get("kind")
            if k in ("and", "or"):
                for it in c.get("items") or []:
                    walk(it, owner)
            elif k == "not":
                walk(c.get("item"), owner)
            elif k in ("isEmpty", "equals", "num"):
                out.append((owner, c))

        walk(f.get("condition"), f["id"])
    return out


def _bound_class(field: dict, v) -> str:
    if v is None:
        return "unanswered"
    lo, hi = field_bounds(field)
    if lo is not None and v < lo:
        return "below"
    if hi is not None and v > hi:
        return "above"
    return "within"


def _representatives(definition: dict, fid: str, visible: bool, is_target: bool,
                     goal: dict, leaves_by_ref: dict) -> list:
    fbd = {f["id"]: f for f in definition.get("fields") or []}
    f = fbd[fid]
    dom = field_domain(f)
    if not visible:
        return [None]
    reps: list = []
    seen = set()
    for v in dom:
        if is_target:
            kind = goal["kind"]
            if kind == "required":
                sig = ("answered", v is not None)
            elif kind == "bound":
                sig = ("bound", _bound_class(f, v))
            else:
                sig = ("cond",)
        else:
            truths = []
            for leaf in leaves_by_ref.get(fid, []):
                truths.append(eng.eval_condition_interpreted(leaf, {fid: v}, fbd))
            sig = ("leaf", tuple(truths))
        if sig in seen:
            continue
        seen.add(sig)
        reps.append(v)
    return reps


def solve_goal(definition: dict, goal: dict, budget: int) -> dict:
    """Goal-directed symbolic search.  Returns {witness, status, steps}.

    status: ``covered`` (witness found), ``unsatisfiable`` (search completed
    with no witness), ``budget`` (ran out before completing).
    """
    fields = definition.get("fields") or []
    fbd = {f["id"]: f for f in fields}
    target = goal["fieldId"]
    if target not in fbd:
        return {"status": "unsatisfiable", "steps": 0, "witness": None}
    anc = _ancestors(definition, target)
    if goal["kind"] == "condition":
        needed = set(anc)  # target's own value does not affect its visibility
    else:
        needed = set(anc) | {target}
    order_all = compute_graph(fields)["order"]
    order = [fid for fid in order_all if fid in needed]

    # Leaves owned by fields that can affect this goal's path.
    owners = needed | {target}
    leaves_by_ref: dict[str, list] = {}
    for owner, leaf in _collect_leaves(definition):
        if owner in owners:
            leaves_by_ref.setdefault(leaf["fieldId"], []).append(leaf)

    eff: dict[str, Any] = {}
    canon: dict[str, Any] = {}
    steps = [0]
    overflow = [False]
    found = [None]

    def dfs(i: int) -> bool:
        if found[0] is not None:
            return True
        if overflow[0]:
            return True
        if i == len(order):
            raw = _to_raw(definition, canon)
            r1 = eng.evaluate(definition, raw)
            vis = set(r1["visible"])
            fillable = {fid: raw[fid] for fid in vis if raw.get(fid) is not None}
            res = eng.evaluate(definition, fillable)
            if goal_satisfied(definition, goal, res):
                found[0] = dict(canon)
                return True
            return False

        fid = order[i]
        f = fbd[fid]
        cond = f.get("condition")
        visible = True if cond is None else eng.eval_condition_interpreted(cond, eff, fbd)
        is_target = fid == target
        reps = _representatives(definition, fid, visible, is_target, goal, leaves_by_ref)
        for v in reps:
            steps[0] += 1
            if steps[0] > budget:
                overflow[0] = True
                return True
            canon[fid] = v
            eff[fid] = v if visible else None
            if dfs(i + 1):
                return True
            eff[fid] = None
            canon.pop(fid, None)
        return False

    dfs(0)
    if found[0] is not None:
        return {"status": "covered", "steps": steps[0], "witness": found[0]}
    if overflow[0]:
        return {"status": "budget", "steps": steps[0], "witness": None}
    return {"status": "unsatisfiable", "steps": steps[0], "witness": None}


def run_symbolic(definition: dict, budget: int = DEFAULT_BUDGET) -> dict:
    goals = build_goals(definition)
    witnesses: dict[str, dict] = {}
    per_goal: dict[str, dict] = {}
    steps_total = 0
    any_budget = False
    for g in goals:
        left = budget - steps_total
        if left <= 0:
            per_goal[g["id"]] = {"status": "budget", "steps": 0, "witness": None}
            any_budget = True
            continue
        out = solve_goal(definition, g, left)
        steps_total += out["steps"]
        any_budget = any_budget or out["status"] == "budget"
        if out["status"] == "covered":
            witnesses[g["id"]] = out["witness"]
        per_goal[g["id"]] = {"status": out["status"], "steps": out["steps"]}

    return {
        "definition": definition,
        "method": "symbolic",
        "goals": goals,
        "witnesses": witnesses,
        "perGoal": per_goal,
        "work": {
            "solveSteps": steps_total,
            "budget": budget,
            "budgetExhausted": any_budget,
            "fullSpace": _space(definition),
        },
        "enumerationComplete": not any_budget,
    }


def _space(definition: dict) -> int:
    n = 1
    for f in definition.get("fields") or []:
        n *= len(field_domain(f))
    return n


# ---------------------------------------------------------------- cases / report


def _present_expected(definition: dict, res: dict) -> dict:
    pres = eng.present_result(definition, res)
    return {
        "visible": pres["visible"],
        "effective": pres["effective"],
        "errors": [{"fieldId": e["fieldId"], "code": e["code"]} for e in res["errors"]],
    }


def _case_key(raw: dict) -> str:
    return json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str)


def build_cases(definition: dict, goals: list[dict], witnesses: dict[str, dict]) -> tuple[list, dict]:
    """Turn per-goal witness assignments into de-duplicated test cases.

    Returns ``(cases, goalId->caseId)``.  Each case is completed (where safe)
    and evaluated with the parent engine to record its expected outcome.
    """
    cases: list = []
    goal_to_case: dict[str, str] = {}
    key_to_case: dict[str, str] = {}
    for g in goals:
        canon = witnesses.get(g["id"])
        if canon is None:
            continue
        completed = complete_assignment(definition, canon, g)
        raw, res = fill_and_eval(definition, completed)
        # The completion is only accepted when it still satisfies the goal.
        if not goal_satisfied(definition, g, res):
            raw, res = fill_and_eval(definition, canon)
            if not goal_satisfied(definition, g, res):
                continue
        # A required-pass goal is best demonstrated with a genuinely valid
        # answer: if the witness yields an error on that field (e.g. a value
        # outside its declared bounds), prefer another answered domain value
        # that satisfies the goal with no error on the target.
        if g["kind"] == "required" and g.get("expect") == "pass":
            f = next((x for x in definition.get("fields") or [] if x["id"] == g["fieldId"]), None)
            cur = raw.get(g["fieldId"])
            cur_bad = any(e["fieldId"] == g["fieldId"] for e in res["errors"])
            if f and (cur in ("",) or cur_bad):
                for v in _safe_fill_value(f):
                    trial = dict(completed)
                    trial[g["fieldId"]] = v
                    traw, tres = fill_and_eval(definition, trial)
                    if goal_satisfied(definition, g, tres) and not any(
                        e["fieldId"] == g["fieldId"] for e in tres["errors"]
                    ):
                        raw, res = traw, tres
                        break
        expected = _present_expected(definition, res)
        key = _case_key({"answers": raw, "expected": expected})
        if key not in key_to_case:
            cid = f"case-{len(cases) + 1}"
            covered = [gg["id"] for gg in goals if goal_satisfied(definition, gg, res)]
            cases.append({
                "id": cid,
                "answers": raw,
                "expected": expected,
                "engineVisible": res["visible"],
                "engineEffective": res["effective"],
                "coveredGoals": covered,
            })
            key_to_case[key] = cid
        goal_to_case[g["id"]] = key_to_case[key]
    return cases, goal_to_case


def _evidence(goal: dict, runs: dict) -> dict:
    """Combine per-method evidence for one goal."""
    ex = runs.get("exhaustive")
    sy = runs.get("symbolic")
    parts = {}
    statuses = []
    if ex is not None:
        if goal["id"] in ex["witnesses"]:
            s = "covered"
        elif ex["enumerationComplete"]:
            s = "unsatisfiable"
        else:
            s = "budget"
        statuses.append(s)
        parts["exhaustive"] = {
            "status": s,
            "evidence": "exhausted" if s == "unsatisfiable" else
                        ("witness" if s == "covered" else "budget"),
            "visited": ex["work"]["visited"],
            "enumeratedSpace": ex["work"]["enumeratedSpace"],
            "budgetExhausted": ex["work"]["budgetExhausted"],
        }
    if sy is not None:
        pg = sy["perGoal"].get(goal["id"], {"status": "budget", "steps": 0})
        s = pg["status"]
        statuses.append(s)
        parts["symbolic"] = {
            "status": s,
            "evidence": "unsatisfiable" if s == "unsatisfiable" else
                        ("witness" if s == "covered" else "budget"),
            "steps": pg["steps"],
        }
    if "covered" in statuses:
        combined = "covered"
    elif statuses and all(s == "unsatisfiable" for s in statuses):
        combined = "unreachable"
    else:
        combined = "unknown"
    return {"status": combined, "methods": parts}


def build_report(definition: dict, method: str = "both", budget: int = DEFAULT_BUDGET) -> dict:
    runs = {}
    if method in ("exhaustive", "both"):
        runs["exhaustive"] = run_exhaustive(definition, budget)
    if method in ("symbolic", "both"):
        runs["symbolic"] = run_symbolic(definition, budget)

    goals = build_goals(definition)
    # Collect witnesses from every strategy that ran.
    witnesses: dict[str, dict] = {}
    for name, r in runs.items():
        for gid, w in r["witnesses"].items():
            witnesses.setdefault(gid, w)

    cases, goal_to_case = build_cases(definition, goals, witnesses)

    goal_rows = []
    counts = {"covered": 0, "unreachable": 0, "unknown": 0}
    for g in goals:
        ev = _evidence(g, runs)
        row = dict(g)
        row["status"] = ev["status"]
        row["evidence"] = ev["methods"]
        row["caseId"] = goal_to_case.get(g["id"])
        row["witness"] = None
        if row["caseId"]:
            case = next(c for c in cases if c["id"] == row["caseId"])
            row["witness"] = case["answers"]
        counts[{"covered": "covered", "unreachable": "unreachable"}.get(ev["status"], "unknown")] += 1
        goal_rows.append(row)

    work = {}
    for name, r in runs.items():
        work[name] = r["work"]
    summary = {
        "totalGoals": len(goals),
        "covered": counts["covered"],
        "unreachable": counts["unreachable"],
        "unknown": counts["unknown"],
        "cases": len(cases),
    }
    notes = []
    if method == "exhaustive":
        if runs["exhaustive"]["work"]["budgetExhausted"]:
            notes.append("穷举预算用尽：未核查完的目标不能据此判定分支不可达。")
        else:
            notes.append("穷举已在声明域内完整枚举：标记为不可达的目标均已穷尽。")
    elif method == "symbolic":
        if runs["symbolic"]["work"]["budgetExhausted"]:
            notes.append("符号求解预算用尽：未核查完的目标约束未求完，不能判定不可达。")
        else:
            notes.append("符号求解对每条目标均完成：标记为不可达的目标约束均不可满足。")
    else:
        ex_done = not runs["exhaustive"]["work"]["budgetExhausted"]
        sy_done = not runs["symbolic"]["work"]["budgetExhausted"]
        if ex_done and sy_done:
            notes.append("穷举与符号两路均完成：不可达目标同时具备“已穷尽”与“约束不可满足”依据。")
        elif counts["unknown"]:
            which = "穷举" if not ex_done else "符号"
            notes.append(f"{which}在预算内未核查完，未知目标保持“未核查完”，不能判定不可达。")
        else:
            notes.append("所有目标均在预算内找到见证；仅当另一路完整时才对不可达目标给出双重依据。")
    notes.append("工具只证明上述声明测试域内的情形，不宣称覆盖任意输入。")

    return {
        "definitionHash": hashlib.sha256(
            json.dumps(definition, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest(),
        "method": method,
        "budget": budget,
        "domains": {f["id"]: {"type": f.get("type"), "values": display_domain(f)}
                    for f in definition.get("fields") or []},
        "goals": goal_rows,
        "cases": cases,
        "work": work,
        "summary": summary,
        "notes": notes,
    }


def localize_diff(definition: dict, expected: dict, actual: dict) -> list[dict]:
    """Localize an expected-vs-server mismatch to concrete fields + conditions."""
    fbd = {f["id"]: f for f in definition.get("fields") or []}
    diffs = []
    exp_vis = set(expected.get("visible", []))
    act_vis = set(actual.get("visible", []))
    for fid in sorted(exp_vis ^ act_vis):
        f = fbd.get(fid, {})
        diffs.append({
            "fieldId": fid,
            "kind": "visibility",
            "condition": f.get("condition"),
            "label": f.get("label"),
        })
    exp_eff = expected.get("effective", {})
    act_eff = actual.get("effective", {})
    for fid in sorted(set(exp_eff) | set(act_eff)):
        if exp_eff.get(fid) != act_eff.get(fid):
            f = fbd.get(fid, {})
            diffs.append({
                "fieldId": fid,
                "kind": "effective",
                "expected": exp_eff.get(fid),
                "actual": act_eff.get(fid),
                "condition": f.get("condition"),
                "label": f.get("label"),
            })
    exp_err = {(e["fieldId"], e["code"]) for e in expected.get("errors", [])}
    act_err = {(e["fieldId"], e["code"]) for e in actual.get("errors", [])}
    for fid, code in sorted(exp_err ^ act_err):
        f = fbd.get(fid, {})
        diffs.append({
            "fieldId": fid,
            "kind": "error",
            "code": code,
            "inExpected": (fid, code) in exp_err,
            "condition": f.get("condition"),
            "label": f.get("label"),
        })
    return diffs


# ---------------------------------------------------------------- fingerprints


def field_fingerprint(field: dict) -> dict:
    lo, hi = field_bounds(field)
    opts = [o.get("value") for o in field.get("options") or [] if isinstance(o, dict)]
    return {
        "id": field.get("id"),
        "type": field.get("type"),
        "scale": field.get("scale"),
        "options": sorted(opts) if opts else None,
        "condition": field.get("condition"),
        "bounds": {"min": lo, "max": hi} if (lo is not None or hi is not None) else None,
    }


def definition_fingerprint(definition: dict) -> dict:
    return {f["id"]: field_fingerprint(f) for f in definition.get("fields") or []}


def adaptation_status(case: dict, current_fp: dict) -> dict:
    """Compare a stored regression case against the current definition.

    A case is ``needs_adaptation`` when a field it references was deleted or its
    type / decimal scale / used option value changed.  Matching is strictly by
    stable field id — never by label — so a removed field is not silently
    re-bound to a new field that happens to share a name.
    """
    answers = case.get("answers") or {}
    reasons = []
    for fid in answers.keys():
        cur = current_fp.get(fid)
        if cur is None:
            reasons.append({"fieldId": fid, "reason": "field_removed"})
            continue
        old = (case.get("fingerprint") or {}).get(fid)
        if old is None:
            continue
        if old.get("type") != cur.get("type"):
            reasons.append({"fieldId": fid, "reason": "type_changed",
                            "from": old.get("type"), "to": cur.get("type")})
        elif old.get("scale") != cur.get("scale"):
            reasons.append({"fieldId": fid, "reason": "scale_changed",
                            "from": old.get("scale"), "to": cur.get("scale")})
        elif old.get("options") != cur.get("options") and cur.get("type") == "single_select":
            reasons.append({"fieldId": fid, "reason": "option_changed"})
    return {"needsAdaptation": bool(reasons), "reasons": reasons}
