import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import EmptyState, { InlineError } from "../components/EmptyState";
import {
  agentStatusLabel,
  artifactLabel,
  artifactLink,
  batchDeleteSummary,
  budgetPercent,
  canCancelRun,
  canCreateRun,
  canDecideApproval,
  canDeleteRun,
  canRetryRun,
  deletableRunIds,
  firstLine,
  formatElapsed,
  groupSteps,
  stepKindLabel,
  stepStatusLabel,
  usageTokens,
  type AgentRun,
  type AgentRunDetail,
  type Artifact,
  type BatchDeleteResult,
} from "../agent";
import {
  EXECUTION_ROLES,
  TEAM_BUDGET_KEYS,
  canStartTeamRun,
  defaultTeamBudget,
  roleLabel,
  validateParticipants,
  validateTeamBudget,
  type TeamRoleConfig,
} from "../agentTeam";
import { useAuth } from "../auth-context";
import { api } from "../client";
import { useLiveSnapshot } from "../live";
import { errorText } from "../types";

const BUDGET_LABELS: Record<string, string> = {
  max_steps: "步数",
  max_tokens: "Token",
  max_tool_calls: "工具调用",
  max_seconds: "时长",
};

const TEAM_BUDGET_LABELS: Record<string, string> = {
  max_tokens: "Token",
  max_tool_calls: "工具调用",
  max_turns: "轮次",
  max_seconds: "时长（秒）",
};

function usageValue(run: AgentRun, key: string): number {
  const usage = run.usage ?? {};
  if (key === "max_tokens") return usageTokens(usage);
  if (key === "max_steps") return Number(usage.steps ?? 0) || 0;
  if (key === "max_tool_calls") return Number(usage.tool_calls ?? 0) || 0;
  if (key === "max_seconds") {
    return Math.round((Number(usage.elapsed_ms ?? 0) || 0) / 1000);
  }
  return 0;
}

export default function Assistant() {
  const { user: me } = useAuth();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [goal, setGoal] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [confirmBatch, setConfirmBatch] = useState(false);
  const [batchMessage, setBatchMessage] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [tab, setTab] = useState<"single" | "team">("single");
  const [teamGoal, setTeamGoal] = useState("");
  const [teamRoles, setTeamRoles] = useState<string[]>(["scout", "creator", "critic", "publisher"]);
  const [teamBudget, setTeamBudget] = useState<Record<string, number>>(defaultTeamBudget());
  const [teamError, setTeamError] = useState("");

  const runs = useQuery({
    queryKey: ["agent-runs"],
    queryFn: () => api<AgentRun[]>("/agent/runs?limit=50"),
  });

  const selectableIds = deletableRunIds(runs.data ?? [], me);
  const checkedIds = selectedIds.filter((id) => selectableIds.includes(id));
  const allChecked =
    selectableIds.length > 0 && checkedIds.length === selectableIds.length;

  const activeId = selected ?? runs.data?.[0]?.id ?? null;
  const detail = useQuery({
    queryKey: ["agent-run", activeId],
    queryFn: () => api<AgentRunDetail>(`/agent/runs/${activeId}`),
    enabled: Boolean(activeId),
  });

  useLiveSnapshot<AgentRunDetail>(
    ["agent-run", activeId],
    activeId ? `/agent/runs/${activeId}/stream` : null,
    {
      onSnapshot: (snapshot) => {
        queryClient.setQueryData<AgentRun[]>(["agent-runs"], (items) =>
          items?.map((item) =>
            item.id === snapshot.id ? { ...item, ...snapshot } : item,
          ),
        );
      },
      onSettled: () => {
        void queryClient.invalidateQueries({ queryKey: ["agent-runs"] });
      },
    },
  );

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["agent-runs"] });
    void queryClient.invalidateQueries({ queryKey: ["agent-run", activeId] });
  };

  const toggleSelected = (id: string) =>
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );

  const toggleAllSelected = () =>
    setSelectedIds(allChecked ? [] : selectableIds);

  const createRun = useMutation({
    mutationFn: () =>
      api<AgentRun>("/agent/runs", {
        method: "POST",
        body: JSON.stringify({ goal }),
      }),
    onSuccess: (run) => {
      setGoal("");
      setError("");
      setSelected(run.id);
      refresh();
    },
    onError: (err) => setError(errorText(err)),
  });

  const cancelRun = useMutation({
    mutationFn: (runId: string) =>
      api<AgentRun>(`/agent/runs/${runId}/cancel`, { method: "POST" }),
    onSuccess: refresh,
    onError: (err) => setError(errorText(err)),
  });

  const retryRun = useMutation({
    mutationFn: (runId: string) =>
      api<AgentRun>(`/agent/runs/${runId}/retry`, { method: "POST" }),
    onSuccess: (run) => {
      setSelected(run.id);
      refresh();
    },
    onError: (err) => setError(errorText(err)),
  });

  const deleteRun = useMutation({
    mutationFn: (runId: string) =>
      api<void>(`/agent/runs/${runId}`, { method: "DELETE" }),
    onSuccess: (_data, runId) => {
      setConfirmDeleteId(null);
      setSelected(null);
      // 后端级联删除了步骤/审批/子运行，缓存里也要整条摘掉。
      queryClient.setQueryData<AgentRun[]>(["agent-runs"], (items) =>
        items?.filter((item) => item.id !== runId),
      );
      queryClient.removeQueries({ queryKey: ["agent-run", runId] });
      void queryClient.invalidateQueries({ queryKey: ["agent-runs"] });
    },
    onError: (err) => setError(errorText(err)),
  });

  const batchDelete = useMutation({
    mutationFn: (ids: string[]) =>
      api<BatchDeleteResult>("/agent/runs/batch-delete", {
        method: "POST",
        body: JSON.stringify({ ids }),
      }),
    onSuccess: (result) => {
      setConfirmBatch(false);
      setSelectedIds((prev) =>
        prev.filter((id) => !result.deleted.includes(id)),
      );
      setBatchMessage(batchDeleteSummary(result));
      if (activeId && result.deleted.includes(activeId)) setSelected(null);
      queryClient.setQueryData<AgentRun[]>(["agent-runs"], (items) =>
        items?.filter((item) => !result.deleted.includes(item.id)),
      );
      for (const id of result.deleted) {
        queryClient.removeQueries({ queryKey: ["agent-run", id] });
      }
      void queryClient.invalidateQueries({ queryKey: ["agent-runs"] });
    },
    onError: (err) => setBatchMessage(errorText(err)),
  });

  const decide = useMutation({
    mutationFn: (input: { id: string; decision: "approve" | "reject" }) =>
      api<AgentRun>(`/agent/approvals/${input.id}/decide`, {
        method: "POST",
        body: JSON.stringify({ decision: input.decision, note }),
      }),
    onSuccess: () => {
      setNote("");
      refresh();
    },
    onError: (err) => setError(errorText(err)),
  });

  const roleConfigs = useQuery({
    queryKey: ["team-roles"],
    queryFn: () => api<TeamRoleConfig[]>("/agent/team/roles"),
  });

  const createTeam = useMutation({
    mutationFn: () => api<AgentRun>("/agent/team/runs", {
      method: "POST",
      body: JSON.stringify({ goal: teamGoal, roles: teamRoles, budget: teamBudget }),
    }),
    onSuccess: () => {
      setTeamGoal(""); setTeamError("");
      queryClient.invalidateQueries({ queryKey: ["agent-runs"] });
    },
    onError: (err) => setTeamError(errorText(err)),
  });

  const submitTeam = () => {
    if (!teamGoal.trim()) {
      setTeamError("目标不能为空");
      return;
    }
    const participantError = validateParticipants(teamRoles, roleConfigs.data ?? []);
    if (participantError) {
      setTeamError(participantError);
      return;
    }
    const budgetError = validateTeamBudget(teamBudget);
    if (budgetError) {
      setTeamError(budgetError);
      return;
    }
    setTeamError("");
    createTeam.mutate();
  };

  const run = detail.data ?? null;
  const pending = run?.pending_approval ?? null;
  const artifacts = Array.isArray(run?.result?.artifacts)
    ? (run.result.artifacts as Artifact[])
    : [];
  const canDecide = run && me ? canDecideApproval(run, me) : false;
  const planSummary =
    typeof run?.plan?.summary === "string" ? run.plan.summary.trim() : "";
  const noteRequired = note.trim().length === 0;

  return (
    <div className="space-y-6">
      <header className="space-y-2">
        <h1 className="text-2xl font-semibold">AI 助理</h1>
        <p className="text-sm text-ink-500">
          描述目标，助理会规划步骤并调用工具；发布前仍需你确认。
        </p>
      </header>

      {me && canCreateRun(me.role) && (
        <section className="card space-y-3 p-4">
          <div className="flex gap-1 rounded-lg border border-line bg-surface p-1 text-sm">
            <button
              type="button"
              className={`flex-1 rounded-md px-2 py-1 ${
                tab === "single" ? "bg-brand-50 text-brand-700" : "text-ink-500"
              }`}
              onClick={() => setTab("single")}
            >
              单 Agent
            </button>
            <button
              type="button"
              className={`flex-1 rounded-md px-2 py-1 ${
                tab === "team" ? "bg-brand-50 text-brand-700" : "text-ink-500"
              }`}
              onClick={() => setTab("team")}
            >
              协作团队
            </button>
          </div>
          {tab === "single" ? (
            <>
              <textarea
                className="input min-h-24 w-full"
                placeholder="例如：为「秋季护肤」项目写一版小红书文案并准备发布草稿"
                value={goal}
                maxLength={4000}
                onChange={(event) => setGoal(event.target.value)}
              />
              <div className="flex items-center justify-between">
                <span className="text-xs text-ink-500">{goal.length}/4000</span>
                <button
                  type="button"
                  className="btn-primary"
                  disabled={!goal.trim() || createRun.isPending}
                  onClick={() => createRun.mutate()}
                >
                  {createRun.isPending ? "提交中…" : "开始"}
                </button>
              </div>
            </>
          ) : (
            <>
              <textarea
                className="input min-h-24 w-full"
                placeholder="例如：为「秋季护肤」项目完成调研、创作、审稿并准备交付草稿"
                value={teamGoal}
                maxLength={4000}
                onChange={(event) => setTeamGoal(event.target.value)}
              />
              <div className="space-y-1">
                <p className="text-xs text-ink-500">参与角色</p>
                <label className="flex items-center gap-2 text-sm text-ink-500">
                  <input type="checkbox" checked disabled />
                  Lead 规划（固定参与）
                </label>
                {EXECUTION_ROLES.map((role) => {
                  const config = roleConfigs.data?.find((item) => item.role === role);
                  const locked = role === "creator";
                  return (
                    <label key={role} className="flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={teamRoles.includes(role)}
                        disabled={locked}
                        onChange={(event) =>
                          setTeamRoles((prev) =>
                            event.target.checked
                              ? [...prev, role]
                              : prev.filter((item) => item !== role),
                          )
                        }
                      />
                      {config?.label ?? roleLabel(role)}
                      {locked && <span className="text-xs text-ink-500">（必选）</span>}
                      {config && !config.enabled && (
                        <span className="text-xs text-coral-600">（已关闭）</span>
                      )}
                    </label>
                  );
                })}
              </div>
              <details>
                <summary className="cursor-pointer text-xs text-ink-500">
                  预算（只能调低，不能超过上限）
                </summary>
                <div className="mt-2 grid grid-cols-2 gap-2">
                  {TEAM_BUDGET_KEYS.map((key) => (
                    <label key={key} className="space-y-1 text-xs text-ink-500">
                      <span>{TEAM_BUDGET_LABELS[key]}</span>
                      <input
                        type="number"
                        className="input w-full"
                        min={1}
                        value={teamBudget[key]}
                        onChange={(event) =>
                          setTeamBudget((prev) => ({
                            ...prev,
                            [key]: Number(event.target.value),
                          }))
                        }
                      />
                    </label>
                  ))}
                </div>
              </details>
              {teamError && <p className="text-sm text-coral-600">{teamError}</p>}
              <div className="flex items-center justify-between">
                <span className="text-xs text-ink-500">{teamGoal.length}/4000</span>
                <button
                  type="button"
                  className="btn-primary"
                  disabled={!me || !canStartTeamRun(me.role) || createTeam.isPending}
                  onClick={submitTeam}
                >
                  {createTeam.isPending ? "提交中…" : "发起团队"}
                </button>
              </div>
            </>
          )}
        </section>
      )}

      {error && <InlineError>{error}</InlineError>}

      <div className="grid gap-6 lg:grid-cols-[320px_1fr]">
        <aside className="card divide-y divide-line">
          {selectableIds.length > 0 && (
            <div className="space-y-2 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <label className="flex items-center gap-2 text-xs text-ink-500">
                  <input
                    type="checkbox"
                    checked={allChecked}
                    onChange={toggleAllSelected}
                  />
                  全选可删除（{selectableIds.length}）
                </label>
                {confirmBatch && checkedIds.length > 0 ? (
                  <span className="flex flex-wrap items-center gap-2 text-xs text-coral-600">
                    删除 {checkedIds.length} 条运行记录？
                    <button
                      type="button"
                      className="rounded bg-coral-600 px-2 py-1 text-xs font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                      disabled={batchDelete.isPending}
                      onClick={() => batchDelete.mutate(checkedIds)}
                    >
                      {batchDelete.isPending ? "删除中…" : "确认删除"}
                    </button>
                    <button
                      type="button"
                      className="rounded px-2 py-1 text-xs text-ink-500 hover:text-ink-900"
                      onClick={() => setConfirmBatch(false)}
                    >
                      取消
                    </button>
                  </span>
                ) : (
                  <button
                    type="button"
                    className="rounded border border-coral-100 px-2 py-1 text-xs text-coral-600 hover:border-coral-600 disabled:opacity-50"
                    disabled={checkedIds.length === 0}
                    onClick={() => setConfirmBatch(true)}
                  >
                    批量删除
                  </button>
                )}
              </div>
            </div>
          )}
          {batchMessage && (
            <p className="p-3 text-xs text-ink-500">{batchMessage}</p>
          )}
          {runs.isLoading && <p className="p-4 text-sm text-ink-500">加载中…</p>}
          {runs.data?.length === 0 && (
            <div className="p-4">
              <EmptyState
                title="还没有任务"
                hint="在右侧输入目标，助理会创建并跟踪运行。"
              />
            </div>
          )}
          {runs.data?.map((item) => {
            const selectable = selectableIds.includes(item.id);
            return (
              <div
                key={item.id}
                className={`flex items-start gap-2 p-3 ${
                  item.id === activeId ? "bg-brand-50" : ""
                }`}
              >
                {selectable && (
                  <input
                    type="checkbox"
                    className="mt-1"
                    aria-label="选择该运行"
                    checked={checkedIds.includes(item.id)}
                    onChange={() => toggleSelected(item.id)}
                  />
                )}
                <button
                  type="button"
                  onClick={() =>
                    item.mode === "team"
                      ? navigate(`/assistant/teams/${item.id}`)
                      : setSelected(item.id)
                  }
                  className="block w-full text-left"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex items-center gap-1">
                      <span className="badge bg-brand-100 text-brand-700">
                        {agentStatusLabel(item.status)}
                      </span>
                      {item.mode === "team" && (
                        <span className="badge bg-line text-ink-500">协作团队</span>
                      )}
                    </span>
                    <span className="text-xs text-ink-500">
                      {formatElapsed(item.started_at, item.finished_at)}
                    </span>
                  </div>
                  <p className="mt-1 line-clamp-2 text-sm">{firstLine(item.goal)}</p>
                  {item.pending_approval && (
                    <p className="mt-1 text-xs text-coral-600">等待审批</p>
                  )}
                </button>
              </div>
            );
          })}
        </aside>

        <section className="space-y-4">
          {!run && <p className="text-sm text-ink-500">选择或创建一个任务。</p>}
          {run && (
            <>
              <div className="card space-y-3 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-lg font-medium">{firstLine(run.goal, 80)}</h2>
                  <span className="badge bg-brand-100 text-brand-700">
                    {agentStatusLabel(run.status)}
                  </span>
                </div>
                <p className="whitespace-pre-wrap text-sm text-ink-700">
                  {run.goal}
                </p>
                {planSummary && (
                  <div className="space-y-1">
                    <p className="text-xs text-ink-500">计划</p>
                    <p className="whitespace-pre-wrap text-sm text-ink-700">
                      {planSummary}
                    </p>
                  </div>
                )}
                {run.error_code && (
                  <p className="text-sm text-coral-600">
                    {run.error_message || run.error_code}
                  </p>
                )}
                <div className="flex flex-wrap gap-2">
                  {me && canCancelRun(run, me) && (
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={cancelRun.isPending}
                      onClick={() => cancelRun.mutate(run.id)}
                    >
                      取消任务
                    </button>
                  )}
                  {me && canRetryRun(run.status, me.role) && (
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={retryRun.isPending}
                      onClick={() => retryRun.mutate(run.id)}
                    >
                      重新运行
                    </button>
                  )}
                  {me &&
                    canDeleteRun(run, me) &&
                    (confirmDeleteId === run.id ? (
                      <span className="flex flex-wrap items-center gap-2 rounded border border-coral-100 px-3 py-1.5 text-xs text-coral-600">
                        运行记录与步骤删除后无法恢复
                        <button
                          type="button"
                          className="rounded bg-coral-600 px-2 py-1 text-xs font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                          disabled={deleteRun.isPending}
                          onClick={() => deleteRun.mutate(run.id)}
                        >
                          {deleteRun.isPending ? "删除中…" : "确认删除"}
                        </button>
                        <button
                          type="button"
                          className="rounded px-2 py-1 text-xs text-ink-500 hover:text-ink-900"
                          onClick={() => setConfirmDeleteId(null)}
                        >
                          取消
                        </button>
                      </span>
                    ) : (
                      <button
                        type="button"
                        className="rounded border border-coral-100 px-3 py-1.5 text-xs text-coral-600 hover:border-coral-600"
                        onClick={() => setConfirmDeleteId(run.id)}
                      >
                        删除任务
                      </button>
                    ))}
                </div>
              </div>

              <div className="card space-y-3 p-4">
                <h3 className="text-sm font-medium text-ink-700">预算</h3>
                {Object.keys(run.budget).length === 0 && (
                  <p className="text-sm text-ink-500">使用服务端默认预算。</p>
                )}
                {Object.entries(run.budget).map(([key, max]) => {
                  const used = usageValue(run, key);
                  const percent = budgetPercent(used, Number(max));
                  return (
                    <div key={key} className="space-y-1">
                      <div className="flex justify-between text-xs text-ink-500">
                        <span>{BUDGET_LABELS[key] ?? key}</span>
                        <span>
                          {used} / {max}
                        </span>
                      </div>
                      <div className="h-2 rounded bg-line">
                        <div
                          className="h-2 rounded bg-brand-500"
                          style={{ width: `${percent}%` }}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>

              {pending && (
                <div className="card space-y-3 border border-coral-100 bg-coral-50 p-4">
                  <h3 className="text-sm font-medium">
                    待确认：{pending.tool_name}
                  </h3>
                  {run.parent_run_id && (
                    <p className="text-xs text-ink-500">
                      团队 · {roleLabel(run.role ?? "")}
                      <Link
                        className="ml-2 text-brand-700 underline"
                        to={`/assistant/teams/${run.parent_run_id}`}
                      >
                        查看团队运行
                      </Link>
                    </p>
                  )}
                  <pre className="max-h-48 overflow-auto rounded bg-paper p-3 text-xs">
                    {JSON.stringify(pending.payload, null, 2)}
                  </pre>
                  {canDecide ? (
                    <>
                      <input
                        className="input w-full"
                        placeholder="审批备注（通过可选，驳回必填）"
                        value={note}
                        maxLength={2000}
                        onChange={(event) => setNote(event.target.value)}
                      />
                      <p className="text-xs text-ink-500">
                        驳回需填写备注说明原因。
                      </p>
                      <div className="flex gap-2">
                        <button
                          type="button"
                          className="btn-primary"
                          disabled={decide.isPending}
                          onClick={() =>
                            decide.mutate({ id: pending.id, decision: "approve" })
                          }
                        >
                          通过
                        </button>
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={decide.isPending || noteRequired}
                          onClick={() =>
                            decide.mutate({ id: pending.id, decision: "reject" })
                          }
                        >
                          驳回
                        </button>
                      </div>
                    </>
                  ) : (
                    <p className="text-sm text-ink-500">
                      等待其他管理员确认；发起人不能审批自己的任务。
                    </p>
                  )}
                </div>
              )}

              <div className="card space-y-4 p-4">
                <h3 className="text-sm font-medium text-ink-700">步骤</h3>
                {run.steps.length === 0 && (
                  <p className="text-sm text-ink-500">尚未产生步骤。</p>
                )}
                {groupSteps(run.steps).map((group, index) => (
                  <div
                    key={group.llm?.step_index ?? `lead-${index}`}
                    className="space-y-2 border-l-2 border-line pl-3"
                  >
                    {group.llm && (
                      <p className="text-xs text-ink-500">
                        {stepKindLabel(group.llm.kind)} #{group.llm.step_index}
                        {group.llm.status !== "ok" &&
                          ` · ${stepStatusLabel(group.llm.status)}`}
                      </p>
                    )}
                    {group.actions.map((step) => {
                      const summary =
                        typeof step.output?.summary === "string"
                          ? step.output.summary.trim()
                          : "";
                      return (
                        <div key={step.step_index} className="rounded bg-paper p-2">
                          <div className="flex items-center justify-between gap-2 text-sm">
                            <span>
                              {stepKindLabel(step.kind)}
                              {step.tool_name ? ` · ${step.tool_name}` : ""}
                            </span>
                            <span className="flex items-center gap-2">
                              {step.duration_ms > 0 && (
                                <span className="text-xs text-ink-500">
                                  {step.duration_ms >= 1000
                                    ? `${(step.duration_ms / 1000).toFixed(1)}s`
                                    : `${step.duration_ms}ms`}
                                </span>
                              )}
                              <span className="badge bg-brand-100 text-brand-700">
                                {stepStatusLabel(step.status)}
                              </span>
                            </span>
                          </div>
                          {summary && (
                            <p className="mt-1 text-xs text-ink-700">{summary}</p>
                          )}
                          {step.error && (
                            <p className="mt-1 text-xs text-coral-600">{step.error}</p>
                          )}
                        </div>
                      );
                    })}
                  </div>
                ))}
              </div>

              {run.result_text && (
                <div className="card space-y-2 p-4">
                  <h3 className="text-sm font-medium text-ink-700">结果</h3>
                  <p className="whitespace-pre-wrap text-sm">{run.result_text}</p>
                </div>
              )}

              {artifacts.length > 0 && (
                <div className="card space-y-2 p-4">
                  <h3 className="text-sm font-medium text-ink-700">产物</h3>
                  <ul className="space-y-2">
                    {artifacts.map((artifact, index) => (
                      <li key={`${artifact.type}-${artifact.id}-${index}`}>
                        <a
                          className="text-sm text-brand-700 underline"
                          href={artifactLink(artifact)}
                        >
                          {artifactLabel(artifact.type ?? "")}
                          {artifact.title ? `：${artifact.title}` : ""}
                        </a>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}
        </section>
      </div>
    </div>
  );
}
