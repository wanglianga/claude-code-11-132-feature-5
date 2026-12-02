import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { CoverageResponse, Evaluation, FormDetail } from "../types";
import type { Definition } from "../engine";
import { EffectiveTable } from "../components/FieldControl";
import { useToast } from "../components/Toast";

const STATUS_LABEL: Record<string, { text: string; cls: string }> = {
  covered: { text: "已覆盖", cls: "ok" },
  unreachable: { text: "不可达", cls: "danger" },
  unknown: { text: "未核查完", cls: "warn" },
};

export function CoveragePage() {
  const [forms, setForms] = useState<{ id: string; name: string; versionCount: number }[]>([]);
  const [form, setForm] = useState<FormDetail | null>(null);
  const [definition, setDefinition] = useState<Definition | null>(null);
  const [method, setMethod] = useState<"exhaustive" | "symbolic" | "both">("both");
  const [budget, setBudget] = useState(20000);
  const [execute, setExecute] = useState(true);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<CoverageResponse | null>(null);
  const [regressions, setRegressions] = useState<{ id: string; name: string; caseCount: number; createdAt: string }[]>([]);
  const toast = useToast();

  const loadForm = useCallback(async (formId?: string) => {
    const list = (await api.forms()).forms;
    setForms(list);
    const meta = await api.meta();
    const chosen = formId ?? meta.sampleFormId ?? list[0]?.id;
    if (!chosen) return;
    const f = await api.form(chosen);
    setForm(f);
    setDefinition(f.definition ?? { schemaVersion: 1, fields: [] });
    setResult(null);
    api.regressions(f.id).then((r) => setRegressions(r.regressions)).catch(() => {});
  }, []);

  useEffect(() => {
    loadForm().catch((e) => toast.push(e.message, "err"));
  }, [loadForm]);

  const run = async () => {
    if (!form || !definition) return;
    setBusy(true);
    try {
      const res = await api.coverage(form.id, { definition, method, budget, execute });
      setResult(res);
      if (execute) {
        toast.push(
          res.run?.allMatched
            ? `生成 ${res.report.summary.cases} 个用例，${res.run?.caseCount} 个在隔离填写器运行并与服务端一致`
            : `有 ${res.run?.mismatched} 个用例与服务端不一致，见差异定位`,
          res.run?.allMatched ? "ok" : "err",
        );
      }
    } catch (e) {
      toast.push((e as Error).message, "err");
    } finally {
      setBusy(false);
    }
  };

  const saveRegression = async () => {
    if (!form || !definition || !result) return;
    try {
      await api.saveRegression(form.id, { definition, name: `回归集 ${new Date().toLocaleString()}`, cases: result.report.cases });
      toast.push("已保存回归集（改类型/删字段后旧用例会标待适配）", "ok");
      const r = await api.regressions(form.id);
      setRegressions(r.regressions);
    } catch (e) {
      toast.push((e as Error).message, "err");
    }
  };

  const rerun = async (regId: string) => {
    if (!definition) return;
    try {
      const r = await api.rerunRegression(regId, definition);
      if (r.needsAdaptation.length) {
        toast.push(`${r.needsAdaptation.length} 个用例待适配（字段变化，不自动接续）；其余 ${r.runnableCases} 个运行${r.allMatched ? "一致" : "存在不一致"}`, "err");
      } else {
        toast.push(`${r.runnableCases} 个用例在隔离填写器运行，${r.allMatched ? "全部与服务端一致" : `${r.mismatched.length} 个不一致`}`, r.allMatched ? "ok" : "err");
      }
    } catch (e) {
      toast.push((e as Error).message, "err");
    }
  };

  if (!form || !definition) return <div className="page"><div className="empty">加载中…</div></div>;

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1 className="page-title">有界覆盖检查</h1>
          <p className="page-desc">
            为每个显示条件真/假、每项必填通过/失败、每个数值界两侧设定覆盖目标，只在设计者声明的有限测试域内生成可实际填写的用例；
            <strong>工具只证明声明域内的情形，不宣称覆盖任意输入</strong>。
          </p>
        </div>
      </div>

      <div className="card">
        <div className="card-head"><h3>运行设置</h3></div>
        <div className="card-body">
          <div className="row wrap" style={{ gap: 12, alignItems: "flex-end" }}>
            <div>
              <label className="field-label">登记表</label>
              <select value={form.id} onChange={(e) => loadForm(e.target.value)} style={{ width: "auto", maxWidth: 280 }}>
                {forms.map((f) => (
                  <option key={f.id} value={f.id}>{f.name}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="field-label">生成策略</label>
              <select value={method} onChange={(e) => setMethod(e.target.value as typeof method)} style={{ width: "auto" }}>
                <option value="both">两路并行（穷举 + 符号）</option>
                <option value="exhaustive">穷举笛卡尔积</option>
                <option value="symbolic">符号约束见证</option>
              </select>
            </div>
            <div>
              <label className="field-label">组合预算</label>
              <input type="number" min={50} max={200000} step={100} value={budget} onChange={(e) => setBudget(Number(e.target.value) || 20000)} style={{ width: 120 }} />
            </div>
            <label className="cbx" style={{ marginBottom: 6 }}>
              <input type="checkbox" checked={execute} onChange={(e) => setExecute(e.target.checked)} />
              隔离填写器运行并调用服务端校验
            </label>
            <button className="btn primary" onClick={run} disabled={busy}>
              {busy ? <span className="spinner" /> : null} 运行覆盖检查
            </button>
            <button className="btn" onClick={saveRegression} disabled={!result}>
              保存为回归集
            </button>
          </div>
          {result && (
            <div className="hint" style={{ marginTop: 10 }}>
              {result.report.notes.map((n, i) => <div key={i}>· {n}</div>)}
            </div>
          )}
        </div>
      </div>

      {result && <ReportView result={result} definition={definition} />}

      {regressions.length > 0 && (
        <div className="card">
          <div className="card-head"><h3>已保存回归集</h3><span className="sub" style={{ marginLeft: "auto" }}>{regressions.length} 个</span></div>
          <div className="card-body" style={{ paddingTop: 8 }}>
            {regressions.map((r) => (
              <div key={r.id} className="row between" style={{ padding: "6px 0", borderBottom: "1px solid var(--surface-2)" }}>
                <div>
                  <strong>{r.name}</strong>
                  <div className="faint small">{r.caseCount} 个用例 · {new Date(r.createdAt).toLocaleString()}</div>
                </div>
                <button className="btn sm" onClick={() => rerun(r.id)}>按当前定义重跑</button>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function ReportView({ result, definition }: { result: CoverageResponse; definition: Definition }) {
  const { report, run } = result;
  const s = report.summary;
  const byField = (fid: string) => definition.fields.find((f) => f.id === fid)?.label ?? fid;
  return (
    <div className="stack">
      <div className="card">
        <div className="card-head"><h3>覆盖概览</h3></div>
        <div className="card-body">
          <div className="grid-4" style={{ gap: 12 }}>
            <Metric num={s.totalGoals} cap="覆盖目标" />
            <Metric num={s.covered} cap="已覆盖" color="var(--ok)" />
            <Metric num={s.unreachable} cap="不可达" color="var(--danger)" />
            <Metric num={s.unknown} cap="未核查完" color="var(--warn)" />
          </div>
          <div className="hint" style={{ marginTop: 10 }}>
            生成 {s.cases} 个去重用例
            {run && ` · 隔离运行 ${run.caseCount} 个 · 服务端一致 ${run.matched}/${run.caseCount}${run.allMatched ? "" : " ⚠有差异"}`}
            {run && ` · 用时 ${run.durationMs.toFixed(0)}ms`}
          </div>
          {run && !run.allMatched && <div className="alert danger" style={{ marginTop: 10 }}>存在用例与服务端校验不一致，见下方差异定位。</div>}
        </div>
      </div>

      <div className="card">
        <div className="card-head">
          <h3>工作记录（实访 / 求解，而非理论空间）</h3>
        </div>
        <div className="card-body" style={{ paddingTop: 8 }}>
          {Object.entries(report.work).map(([name, w]) => (
            <div key={name} className="row wrap" style={{ gap: 8, padding: "5px 0", fontSize: 12.5 }}>
              <span className="chip info">{name === "exhaustive" ? "穷举" : "符号"}</span>
              <span className="mono small">理论全空间 {String(w.fullSpace)}</span>
              {name === "exhaustive" && (
                <>
                  <span className="mono small">枚举空间 {String(w.enumeratedSpace)}</span>
                  <span className="mono small">实际访问 {String(w.visited)}</span>
                  <span className="faint small">无关字段 {String((w.irrelevantFields as string[])?.length ?? 0)} 个未参与枚举</span>
                </>
              )}
              {name === "symbolic" && <span className="mono small">求解步数 {String(w.solveSteps)}</span>}
              {w.budgetExhausted ? <span className="chip warn">预算用尽</span> : <span className="chip ok">完整</span>}
            </div>
          ))}
        </div>
      </div>

      <div className="card">
        <div className="card-head"><h3>覆盖目标</h3><span className="sub" style={{ marginLeft: "auto" }}>{report.goals.length} 个</span></div>
        <div className="card-body" style={{ paddingTop: 8 }}>
          <table className="effective-table">
            <thead><tr><th>目标</th><th>状态</th><th>依据</th><th>见证</th></tr></thead>
            <tbody>
              {report.goals.map((g) => {
                const st = STATUS_LABEL[g.status] ?? STATUS_LABEL.unknown;
                return (
                  <tr key={g.id}>
                    <td className="key">{g.label}<div className="faint mono" style={{ fontSize: 10.5 }}>{g.id}</div></td>
                    <td><span className={`chip ${st.cls}`}>{st.text}</span></td>
                    <td className="small">
                      {Object.entries(g.evidence).map(([m, e]) => (
                        <div key={m} className="mono" style={{ fontSize: 11 }}>
                          {m === "exhaustive" ? "穷举" : "符号"}：{e.evidence}
                          {e.evidence === "witness" && e.visited != null ? `（访问 ${e.visited}）` : ""}
                          {e.evidence === "witness" && e.steps != null ? `（${e.steps} 步）` : ""}
                          {e.evidence === "exhausted" ? `（已穷尽 ${e.enumeratedSpace}）` : ""}
                          {e.evidence === "unsatisfiable" ? "（约束不可满足）" : ""}
                        </div>
                      ))}
                    </td>
                    <td className="small mono" style={{ fontSize: 11 }}>
                      {g.witness ? Object.entries(g.witness).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(" · ") || "（全未答）" : "—"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      <div className="card">
        <div className="card-head"><h3>用例与运行结果</h3></div>
        <div className="card-body" style={{ paddingTop: 8 }}>
          <div className="stack" style={{ gap: 10 }}>
            {report.cases.map((c) => {
              const rc = run?.cases.find((x) => x.caseId === c.id);
              return (
                <div key={c.id} className="case-block" style={{ border: "1px solid var(--line)", borderRadius: 9, padding: 10 }}>
                  <div className="row between" style={{ marginBottom: 6 }}>
                    <strong className="mono small">{c.id}</strong>
                    {rc ? (
                      <div className="row" style={{ gap: 6 }}>
                        <span className={`chip ${rc.accepted ? "ok" : "warn"}`}>{rc.accepted ? "服务端接受" : "服务端拒绝"}</span>
                        <span className={`chip ${rc.matched ? "ok" : "danger"}`}>{rc.matched ? "与预期一致" : "与预期不一致"}</span>
                      </div>
                    ) : <span className="chip">未运行</span>}
                  </div>
                  <div className="small">
                    <span className="muted">填写：</span>
                    <span className="mono">
                      {Object.keys(c.answers).length ? Object.entries(c.answers).map(([k, v]) => `${byField(k)}=${JSON.stringify(v)}`).join(" · ") : "（全部未答）"}
                    </span>
                  </div>
                  <div className="small" style={{ marginTop: 3 }}>
                    <span className="muted">预期错误：</span>
                    <span className="mono">
                      {c.expected.errors.length ? c.expected.errors.map((e) => `${e.fieldId}:${e.code}`).join(" · ") : "无"}
                    </span>
                  </div>
                  {rc && !rc.matched && rc.diff.length > 0 && (
                    <div className="alert danger" style={{ marginTop: 8, fontSize: 12 }}>
                      <strong>差异定位到条件/定义版：</strong>
                      <ul style={{ margin: "4px 0 0", paddingLeft: 16 }}>
                        {rc.diff.map((d, i) => (
                          <li key={i} className="mono" style={{ fontSize: 11 }}>
                            {byField(d.fieldId)} [{d.kind}]
                            {d.condition ? ` 条件=${JSON.stringify(d.condition)}` : ""}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {run && (
        <div className="card">
          <div className="card-head"><h3>服务端有效集合（示例）</h3></div>
          <div className="card-body" style={{ paddingTop: 8 }}>
            <EffectiveTable
              effective={run.cases[0]?.serverEffective as Evaluation["effective"]}
              visible={Object.keys(run.cases[0]?.serverEffective ?? {})}
              definition={definition}
            />
            <div className="hint" style={{ marginTop: 8 }}>
              测试记录 is_test=true，不进入正式提交列表。
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function Metric({ num, cap, color }: { num: number; cap: string; color?: string }) {
  return (
    <div className="metric">
      <span className="num" style={{ color }}>{num}</span>
      <span className="cap">{cap}</span>
    </div>
  );
}
