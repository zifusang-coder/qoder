import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { useAuth } from "../auth-context";
import { api } from "../client";
import EmptyState, { InlineError } from "../components/EmptyState";
import { parsePillars, resolveProfileTarget } from "../profiles";
import {
  errorText,
  type Profile,
  type ProfileList,
  type ProfileMemory,
} from "../types";

type ProfilePayload = Omit<Profile, "id" | "is_active">;

const EMPTY_FORM = {
  name: "",
  account_name: "",
  positioning: "",
  audience: "",
  tone: "",
  taboos: "",
  goals: "",
  platform_focus: "",
  pillars: "",
};

function splitList(value: string): string[] {
  return [
    ...new Set(
      value
        .split(/[,，]/)
        .map((item) => item.trim())
        .filter(Boolean),
    ),
  ].slice(0, 20);
}

function sameList(raw: string, values: string[]): boolean {
  const current = splitList(raw);
  return (
    current.length === values.length &&
    current.every((value, index) => value === values[index])
  );
}

function pillarValues(raw: string): string[] {
  return [...new Set(parsePillars(raw))].slice(0, 20);
}

function samePillars(raw: string, values: string[]): boolean {
  const current = pillarValues(raw);
  return (
    current.length === values.length &&
    current.every((value, index) => value === values[index])
  );
}

function formMatchesPayload(
  form: typeof EMPTY_FORM,
  payload: ProfilePayload,
): boolean {
  return (
    form.name.trim() === payload.name &&
    form.account_name.trim() === payload.account_name &&
    form.positioning.trim() === payload.positioning &&
    form.audience.trim() === payload.audience &&
    form.tone.trim() === payload.tone &&
    sameList(form.taboos, payload.taboos) &&
    sameList(form.goals, payload.goals) &&
    sameList(form.platform_focus, payload.platform_focus) &&
    samePillars(form.pillars, payload.content_pillars)
  );
}

export default function Profiles() {
  const qc = useQueryClient();
  const { canWrite } = useAuth();
  const [form, setForm] = useState(EMPTY_FORM);
  const [formMessage, setFormMessage] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [memoryContent, setMemoryContent] = useState("");
  const [memoryKind, setMemoryKind] = useState("insight");
  const [memoryWeight, setMemoryWeight] = useState("1");
  const [memoryMessage, setMemoryMessage] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);

  const profiles = useQuery({
    queryKey: ["profiles"],
    queryFn: () => api<ProfileList>("/profiles"),
  });

  const items = profiles.data?.items ?? [];
  const selected = resolveProfileTarget(items, selectedId);
  const profileId = selected?.id ?? "";

  const memories = useQuery({
    queryKey: ["memories", profileId],
    queryFn: () => api<ProfileMemory[]>(`/profiles/${profileId}/memories`),
    enabled: Boolean(profileId),
  });

  const createProfile = useMutation({
    mutationFn: (payload: ProfilePayload) =>
      api<Profile>("/profiles", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    onSuccess: (profile, payload) => {
      // Insert the new profile optimistically so `selected` resolves before
      // the list refetch finishes.
      qc.setQueryData<ProfileList>(["profiles"], (old) =>
        old
          ? {
              ...old,
              items: [profile, ...old.items.filter((p) => p.id !== profile.id)],
            }
          : { items: [profile] },
      );
      qc.invalidateQueries({ queryKey: ["profiles"] });
      setSelectedId(profile.id);
      setConfirmDelete(false);
      resetMemoryForm();
      setForm((prev) => (formMatchesPayload(prev, payload) ? EMPTY_FORM : prev));
      setFormMessage("");
    },
  });

  const deleteProfile = useMutation({
    mutationFn: (id: string) =>
      api<void>(`/profiles/${id}`, { method: "DELETE" }),
    onSuccess: (_data, id) => {
      qc.setQueryData<ProfileList>(["profiles"], (old) =>
        old ? { ...old, items: old.items.filter((p) => p.id !== id) } : old,
      );
      qc.removeQueries({ queryKey: ["memories", id] });
      qc.invalidateQueries({ queryKey: ["profiles"] });
      setSelectedId("");
      setConfirmDelete(false);
      resetMemoryForm();
    },
  });

  const addMemory = useMutation({
    mutationFn: (payload: {
      profileId: string;
      content: string;
      kind: string;
      weight: number;
    }) =>
      api<ProfileMemory>(`/profiles/${payload.profileId}/memories`, {
        method: "POST",
        body: JSON.stringify({
          content: payload.content,
          kind: payload.kind,
          weight: payload.weight,
        }),
      }),
    onSuccess: (_memory, vars) => {
      qc.invalidateQueries({ queryKey: ["memories", vars.profileId] });
      setMemoryContent((prev) => (prev === vars.content ? "" : prev));
    },
  });

  function resetMemoryForm() {
    setMemoryContent("");
    setMemoryMessage("");
    addMemory.reset();
  }

  function submitProfile(event: FormEvent) {
    event.preventDefault();
    setFormMessage("");
    const name = form.name.trim();
    if (!name) {
      setFormMessage("请填写画像名称");
      return;
    }
    createProfile.mutate({
      name,
      account_name: form.account_name.trim(),
      positioning: form.positioning.trim(),
      audience: form.audience.trim(),
      tone: form.tone.trim(),
      taboos: splitList(form.taboos),
      goals: splitList(form.goals),
      platform_focus: splitList(form.platform_focus),
      content_pillars: pillarValues(form.pillars),
    });
  }

  function submitMemory(event: FormEvent) {
    event.preventDefault();
    setMemoryMessage("");
    const content = memoryContent.trim();
    if (!content) {
      setMemoryMessage("请输入记忆内容");
      return;
    }
    const weight = Number(memoryWeight);
    if (!Number.isFinite(weight) || weight < 0 || weight > 100) {
      setMemoryMessage("权重需在 0–100 之间");
      return;
    }
    addMemory.mutate({
      profileId,
      content,
      kind: memoryKind.trim() || "insight",
      weight,
    });
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">账号画像</h1>
        <p className="mt-1 text-sm text-ink-500">
          维护账号定位与长期记忆，创作技能会自动注入这些信息。
        </p>
      </div>

      <div className="grid gap-6 lg:grid-cols-[340px_1fr]">
        <div className="space-y-6">
          {canWrite && (
            <form
              className="space-y-3 card p-5"
              onSubmit={submitProfile}
            >
            <h2 className="font-medium">新建画像</h2>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>名称 *</span>
              <input
                className="input text-ink-900"
                maxLength={100}
                required
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="例如：产品经理小林"
              />
            </label>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>账号名</span>
              <input
                className="input text-ink-900"
                maxLength={100}
                value={form.account_name}
                onChange={(e) =>
                  setForm({ ...form, account_name: e.target.value })
                }
                placeholder="平台昵称"
              />
            </label>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>定位</span>
              <textarea
                className="input text-ink-900"
                rows={2}
                maxLength={5000}
                value={form.positioning}
                onChange={(e) =>
                  setForm({ ...form, positioning: e.target.value })
                }
                placeholder="账号提供什么价值"
              />
            </label>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>受众</span>
              <textarea
                className="input text-ink-900"
                rows={2}
                maxLength={5000}
                value={form.audience}
                onChange={(e) =>
                  setForm({ ...form, audience: e.target.value })
                }
                placeholder="目标读者是谁"
              />
            </label>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>语气</span>
              <textarea
                className="input text-ink-900"
                rows={2}
                maxLength={5000}
                value={form.tone}
                onChange={(e) => setForm({ ...form, tone: e.target.value })}
                placeholder="例如：专业、克制、有案例"
              />
            </label>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>禁区（逗号分隔）</span>
              <input
                className="input text-ink-900"
                value={form.taboos}
                onChange={(e) => setForm({ ...form, taboos: e.target.value })}
                placeholder="绝对化用语，竞品名"
              />
            </label>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>目标（逗号分隔）</span>
              <input
                className="input text-ink-900"
                value={form.goals}
                onChange={(e) => setForm({ ...form, goals: e.target.value })}
                placeholder="涨粉，建立专业形象"
              />
            </label>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>重点平台（逗号分隔）</span>
              <input
                className="input text-ink-900"
                value={form.platform_focus}
                onChange={(e) =>
                  setForm({ ...form, platform_focus: e.target.value })
                }
                placeholder="公众号，小红书"
              />
            </label>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>栏目（逗号分隔）</span>
              <input
                className="input text-ink-900"
                value={form.pillars}
                onChange={(e) => setForm({ ...form, pillars: e.target.value })}
                placeholder="工具评测，行业观察"
              />
            </label>
            {(formMessage || createProfile.isError) && (
              <p className="text-sm text-coral-600">
                {formMessage || errorText(createProfile.error)}
              </p>
            )}
            <button
              className="btn-primary w-full"
              disabled={createProfile.isPending}
            >
              {createProfile.isPending ? "创建中…" : "创建画像"}
            </button>
          </form>
          )}

          <section className="space-y-2">
            <h2 className="font-medium">画像列表</h2>
            {profiles.isLoading && (
              <p className="text-sm text-ink-500">加载中…</p>
            )}
            {profiles.isError && (
              <InlineError>{errorText(profiles.error)}</InlineError>
            )}
            {profiles.isSuccess && items.length === 0 && (
              <EmptyState
                title="还没有画像"
                hint="创建画像后，技能与助理会按画像写作。"
              />
            )}
            {items.map((profile) => {
              const active = profile.id === selected?.id;
              return (
                <button
                  key={profile.id}
                  type="button"
                  className={`w-full rounded border p-3 text-left text-sm ${
                    active
                      ? "border-brand-500 bg-brand-50"
                      : "border-line bg-surface hover:border-ink-300"
                  }`}
                  onClick={() => {
                    if (profile.id === selected?.id) return;
                    setSelectedId(profile.id);
                    setConfirmDelete(false);
                    resetMemoryForm();
                  }}
                >
                  <span className="flex items-center justify-between gap-2">
                    <span className="font-medium">{profile.name}</span>
                    {!profile.is_active && (
                      <span className="text-xs text-ink-500">已停用</span>
                    )}
                  </span>
                  <span className="mt-1 block text-xs text-ink-500">
                    {profile.account_name || "未填写账号名"}
                  </span>
                </button>
              );
            })}
          </section>
        </div>

        <div className="space-y-6">
          {selected ? (
            <>
              <section className="space-y-4 card p-6">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h2 className="font-medium">{selected.name}</h2>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs text-ink-500">
                      {selected.account_name || "未填写账号名"}
                    </span>
                    {canWrite &&
                      (confirmDelete ? (
                        <span className="flex flex-wrap items-center gap-2 rounded border border-coral-100 px-3 py-1.5 text-xs text-coral-600">
                          画像及其记忆删除后无法恢复；关联项目会保留但解除绑定
                          <button
                            type="button"
                            className="rounded bg-coral-600 px-2 py-1 text-xs font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                            disabled={deleteProfile.isPending}
                            onClick={() => deleteProfile.mutate(selected.id)}
                          >
                            {deleteProfile.isPending ? "删除中…" : "确认删除"}
                          </button>
                          <button
                            type="button"
                            className="rounded px-2 py-1 text-xs text-ink-500 hover:text-ink-900"
                            onClick={() => setConfirmDelete(false)}
                          >
                            取消
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="rounded border border-coral-100 px-3 py-1.5 text-xs text-coral-600 hover:border-coral-600"
                          onClick={() => setConfirmDelete(true)}
                        >
                          删除画像
                        </button>
                      ))}
                  </div>
                </div>
                {deleteProfile.isError && (
                  <InlineError>{errorText(deleteProfile.error)}</InlineError>
                )}
                <dl className="grid gap-4 text-sm sm:grid-cols-2">
                  <Info label="定位" value={selected.positioning} />
                  <Info label="受众" value={selected.audience} />
                  <Info label="语气" value={selected.tone} />
                </dl>
                <Chips label="禁区" values={selected.taboos} />
                <Chips label="目标" values={selected.goals} />
                <Chips
                  label="重点平台"
                  values={selected.platform_focus}
                />
                <Chips label="栏目" values={selected.content_pillars} />
              </section>

              <section className="space-y-3 card p-6">
                <h2 className="font-medium">画像记忆</h2>
                {canWrite && (
                  <form
                    className="flex flex-wrap items-end gap-2"
                    onSubmit={submitMemory}
                  >
                  <label className="space-y-1 text-sm text-ink-500">
                    <span>添加到画像</span>
                    <select
                      className="input text-ink-900"
                      value={profileId}
                      onChange={(e) => {
                        setSelectedId(e.target.value);
                        setMemoryMessage("");
                        setConfirmDelete(false);
                        addMemory.reset();
                      }}
                    >
                      {items.map((profile) => (
                        <option key={profile.id} value={profile.id}>
                          {profile.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="min-w-40 flex-1 space-y-1 text-sm text-ink-500">
                    <span>新增记忆</span>
                    <input
                      className="input text-ink-900"
                      maxLength={5000}
                      value={memoryContent}
                      onChange={(e) => setMemoryContent(e.target.value)}
                      placeholder="例如：读者更喜欢带数据的长文"
                    />
                  </label>
                  <label className="space-y-1 text-sm text-ink-500">
                    <span>类型</span>
                    <input
                      className="w-28 rounded border border-line bg-white px-3 py-2 text-ink-900"
                      maxLength={32}
                      value={memoryKind}
                      onChange={(e) => setMemoryKind(e.target.value)}
                    />
                  </label>
                  <label className="space-y-1 text-sm text-ink-500">
                    <span>权重</span>
                    <input
                      className="w-24 rounded border border-line bg-white px-3 py-2 text-ink-900"
                      type="number"
                      min={0}
                      max={100}
                      step={1}
                      value={memoryWeight}
                      onChange={(e) => setMemoryWeight(e.target.value)}
                    />
                  </label>
                  <button
                    className="btn-primary"
                    disabled={addMemory.isPending}
                  >
                    {addMemory.isPending ? "添加中…" : "添加"}
                  </button>
                </form>
                )}
                {(memoryMessage || addMemory.isError) && (
                  <p className="text-sm text-coral-600">
                    {memoryMessage || errorText(addMemory.error)}
                  </p>
                )}
                {memories.isLoading && (
                  <p className="text-sm text-ink-500">加载中…</p>
                )}
                {memories.isError && (
                  <InlineError>{errorText(memories.error)}</InlineError>
                )}
                {memories.isSuccess && memories.data.length === 0 && (
                  <EmptyState
                    title="还没有记忆"
                    hint="添加一条记忆，让后续创作更贴近账号风格。"
                  />
                )}
                <ul className="space-y-2">
                  {memories.data?.map((memory) => (
                    <li
                      key={memory.id}
                      className="rounded border border-line bg-white p-3 text-sm"
                    >
                      <p className="whitespace-pre-wrap">{memory.content}</p>
                      <p className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-500">
                        <span>类型：{memory.kind}</span>
                        <span>权重：{memory.weight}</span>
                        <span>来源：{memory.source}</span>
                        {memory.tags.length > 0 && (
                          <span>标签：{memory.tags.join("、")}</span>
                        )}
                      </p>
                    </li>
                  ))}
                </ul>
              </section>
            </>
          ) : (
            <p className="card p-6 text-sm text-ink-500">
              选择左侧画像查看详情与记忆。
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

function Info({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs text-ink-500">{label}</dt>
      <dd className="mt-1 whitespace-pre-wrap text-ink-700">
        {value || "—"}
      </dd>
    </div>
  );
}

function Chips({ label, values }: { label: string; values: string[] }) {
  if (values.length === 0) return null;
  return (
    <div className="text-sm">
      <p className="text-xs text-ink-500">{label}</p>
      <div className="mt-1 flex flex-wrap gap-1">
        {values.map((value, index) => (
          <span
            key={`${value}-${index}`}
            className="rounded bg-brand-50 px-2 py-0.5 text-xs text-ink-700"
          >
            {value}
          </span>
        ))}
      </div>
    </div>
  );
}
