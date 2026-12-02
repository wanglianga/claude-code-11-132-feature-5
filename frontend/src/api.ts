const BASE = import.meta.env.VITE_API_BASE ?? "/api";

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown, message: string) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

export function currentUser(): string {
  return localStorage.getItem("cf.user") ?? "admin";
}

export function setCurrentUser(u: string) {
  localStorage.setItem("cf.user", u);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-User": currentUser(),
      ...(init?.headers ?? {}),
    },
  });
  const text = await res.text();
  const body = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const detail = body?.detail;
    const msg =
      (typeof detail === "string" && detail) ||
      detail?.message ||
      detail?.[0]?.msg ||
      `请求失败 (${res.status})`;
    throw new ApiError(res.status, detail, msg);
  }
  return body as T;
}

export const api = {
  meta: () => request<{ agency: string; noticeNo: string; engine: string; sampleFormId: string }>("/meta"),
  accounts: () => request<{ accounts: import("./types").Account[] }>("/accounts"),
  me: () => request<{ username: string; displayName: string; role: string }>("/me"),
  forms: () => request<{ forms: import("./types").FormSummary[] }>("/forms"),
  form: (id: string) => request<import("./types").FormDetail>(`/forms/${id}`),
  createForm: (body: { name: string; description: string; definition: unknown }) =>
    request<import("./types").FormDetail>("/forms", { method: "POST", body: JSON.stringify(body) }),
  saveFormDraft: (id: string, body: { name?: string; description?: string; definition: unknown }) =>
    request<import("./types").FormDetail>(`/forms/${id}/draft`, { method: "PUT", body: JSON.stringify(body) }),
  validateForm: (id: string, definition: unknown) =>
    request<{ errors: import("./types").ValidationError[]; graph: { deps: Record<string, string[]>; order: string[] } }>(
      `/forms/${id}/validate`,
      { method: "POST", body: JSON.stringify({ definition }) },
    ),
  publish: (id: string) =>
    request<import("./types").VersionDetail & { plan: { status: string; buildMs: number; verifiedProbes: number } }>(
      `/forms/${id}/publish`,
      { method: "POST" },
    ),
  version: (id: string) => request<import("./types").VersionDetail>(`/versions/${id}`),
  evaluateVersion: (id: string, answers: Record<string, unknown>) =>
    request<import("./types").Evaluation>(`/versions/${id}/evaluate`, {
      method: "POST",
      body: JSON.stringify({ answers }),
    }),
  preview: (id: string, answers: Record<string, unknown>) =>
    request<import("./types").Evaluation>(`/forms/${id}/preview`, {
      method: "POST",
      body: JSON.stringify({ answers }),
    }),
  createDraft: (body: { versionId: string; answers: Record<string, unknown>; stash?: Record<string, unknown> }) =>
    request<import("./types").Draft>("/drafts", { method: "POST", body: JSON.stringify(body) }),
  draft: (id: string) => request<import("./types").Draft>(`/drafts/${id}`),
  saveDraft: (id: string, body: { expectedRevision: number; answers: Record<string, unknown>; stash: Record<string, unknown> }) =>
    request<import("./types").Draft>(`/drafts/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  submit: (id: string, body: { requestNo: string; draftRevision: number; versionId?: string; answers: Record<string, unknown>; stash: Record<string, unknown> }) =>
    request<{
      submissionId: string;
      idempotentReplay: boolean;
      effective: Record<string, string | boolean | null>;
      versionRevision: number;
      engineUsed?: string;
      ignoredHidden?: string[];
    }>(`/drafts/${id}/submit`, { method: "POST", body: JSON.stringify(body) }),
  submissions: (formId?: string) =>
    request<{ submissions: import("./types").SubmissionSummary[] }>(
      `/submissions${formId ? `?form_id=${formId}` : ""}`,
    ),
  submission: (id: string) => request<Record<string, unknown>>(`/submissions/${id}`),
  rebuildPlan: (versionId: string) =>
    request<{ status: string; buildMs: number; verifiedProbes: number }>(`/versions/${versionId}/plan/rebuild`, {
      method: "POST",
    }),
  bench: (versionId: string, fills: number) =>
    request<{ fills: number; branches: number; interpretedMs: number; compiledMs: number; speedup: number; consistent: boolean }>(
      `/versions/${versionId}/bench`,
      { method: "POST", body: JSON.stringify({ fills }) },
    ),
  benchHistory: () =>
    request<{ runs: { id: string; mode: string; fills: number; branches: number; totalMs: number; perFillMs: number; createdAt: string }[] }>(
      "/bench",
    ),
  coverage: (formId: string, body: { definition?: unknown; method: "exhaustive" | "symbolic" | "both"; budget?: number; execute?: boolean; name?: string }) =>
    request<import("./types").CoverageResponse>(`/forms/${formId}/coverage`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  saveRegression: (formId: string, body: { definition: unknown; name: string; cases: import("./types").CoverageCase[] }) =>
    request<{ id: string; name: string; caseCount: number }>(`/forms/${formId}/coverage/regressions`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  regressions: (formId: string) =>
    request<{ regressions: { id: string; name: string; versionId: string; createdAt: string; caseCount: number }[] }>(
      `/forms/${formId}/coverage/regressions`,
    ),
  rerunRegression: (regressionId: string, definition: unknown) =>
    request<{
      totalCases: number;
      runnableCases: number;
      needsAdaptation: { caseId: string; reasons: { fieldId: string; reason: string; from?: string; to?: string }[] }[];
      allMatched: boolean;
      mismatched: import("./types").CoverageRunCase[];
      results: import("./types").CoverageRunCase[];
    }>(`/coverage/regressions/${regressionId}/rerun`, {
      method: "POST",
      body: JSON.stringify({ definition }),
    }),
};
