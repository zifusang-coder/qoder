import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useEffect, useState } from "react";
import { useAuth } from "../auth-context";
import { api } from "../client";
import {
  type BotLoginStart,
  type BotLoginStatus,
  type BotSessionStatus,
  botLoginRefetchInterval,
  botLoginStateLabel,
  isBotLoginTerminal,
  isBrowserPlatform,
  browserEnabledSessionLabel,
  qrDataUrl,
  sessionStatusLabel,
} from "../botSessions";
import { notificationAge } from "../notifications";
import EmptyState, { InlineError } from "../components/EmptyState";
import {
  CAPABILITY_LABELS,
  FALLBACK_PLATFORMS,
  type Capability,
  type CredentialField,
  type PlatformSpec,
  specFor,
  usePlatforms,
} from "../platforms";
import { errorText, type Account } from "../types";
import {
  capabilityHint,
  wechatErrorText,
} from "../wechatComments";

type Feedback = { kind: "ok" | "error"; text: string };
type RowFeedback = Feedback & { id: string };

interface CommentTest {
  capability: string;
  ok: boolean;
}

const COMMENT_CAPABILITIES = new Set(["unknown", "available", "unavailable"]);

function defaultMeta(
  platform: string,
): Record<string, string | number | boolean> {
  if (platform === "wechat") {
    return {
      author: "",
      thumb_media_id: "",
      need_open_comment: false,
      only_fans_can_comment: false,
      publish_mode: "draft",
      comment_capability: "",
    };
  }
  if (platform === "toutiao") return { author: "" };
  return {};
}

export function wechatMetaForm(
  meta: Record<string, unknown> | null | undefined,
): Record<string, string | number | boolean> {
  const form = defaultMeta("wechat");
  if (!meta) return form;
  for (const key of Object.keys(form)) {
    const value = meta[key];
    if (
      typeof value === "string" ||
      typeof value === "number" ||
      typeof value === "boolean"
    ) {
      form[key] = value;
    }
  }
  // Empty or unknown stored values would leave the publish_mode select blank.
  if (form.publish_mode !== "draft" && form.publish_mode !== "freepublish") {
    form.publish_mode = "draft";
  }
  return form;
}

export function commentCapabilityLabel(value: unknown): string {
  if (value === "available") return "留言可用";
  if (value === "unavailable") return "留言不可用";
  if (value === "unknown") return "留言待确认";
  return "";
}

function statusLabel(status: string): string {
  if (status === "active") return "已授权";
  if (status === "revoked") return "已停用";
  return status;
}

function sessionDotClass(valid: unknown): string {
  if (valid === true) return "bg-mint-600";
  if (valid === false) return "bg-coral-500";
  return "bg-ink-300";
}

function capabilityClass(capability: string): string {
  if (capability === "auto_publish") {
    return "bg-mint-50 text-mint-700";
  }
  if (capability === "manual_export") {
    return "bg-brand-50 text-brand-700";
  }
  return "bg-brand-50 text-ink-500";
}

function credentialPayload(
  fields: CredentialField[],
  values: Record<string, string>,
): Record<string, string> {
  const payload: Record<string, string> = {};
  for (const field of fields) {
    const value = (values[field.key] ?? "").trim();
    if (value) payload[field.key] = value;
  }
  return payload;
}

export function metaPayload(
  platform: string,
  meta: Record<string, string | number | boolean>,
): Record<string, string | number> {
  if (platform === "wechat") {
    const payload: Record<string, string | number> = {
      thumb_media_id: String(meta.thumb_media_id ?? "").trim(),
      need_open_comment: meta.need_open_comment ? 1 : 0,
      only_fans_can_comment: meta.only_fans_can_comment ? 1 : 0,
    };
    const author = String(meta.author ?? "").trim();
    if (author) payload.author = author;
    // 发布方式只在明确设置时回传：PATCH 只合并提交键，省略会保留原值。
    const mode = String(meta.publish_mode ?? "").trim();
    if (mode) payload.publish_mode = mode;
    // comment_capability 由「检测留言能力」写入；表单默认值不回传，避免
    // 用空串覆盖探测结果。
    const capability = String(meta.comment_capability ?? "").trim();
    if (COMMENT_CAPABILITIES.has(capability)) {
      payload.comment_capability = capability;
    }
    return payload;
  }
  if (platform === "toutiao") {
    const author = String(meta.author ?? "").trim();
    return author ? { author } : {};
  }
  return {};
}

function WechatMetaFields({
  meta,
  onChange,
}: {
  meta: Record<string, string | number | boolean>;
  onChange: (next: Record<string, string | number | boolean>) => void;
}) {
  return (
    <>
      <label className="block space-y-1 text-sm text-ink-500">
        <span>封面素材 ID *</span>
        <input
          className="input text-ink-900"
          maxLength={200}
          required
          value={String(meta.thumb_media_id ?? "")}
          onChange={(e) => onChange({ ...meta, thumb_media_id: e.target.value })}
          placeholder="thumb_media_id"
        />
      </label>
      <label className="block space-y-1 text-sm text-ink-500">
        <span>作者（可选）</span>
        <input
          className="input text-ink-900"
          maxLength={64}
          value={String(meta.author ?? "")}
          onChange={(e) => onChange({ ...meta, author: e.target.value })}
        />
      </label>
      <label className="block space-y-1 text-sm text-ink-500">
        <span>发布方式</span>
        <select
          className="input text-ink-900"
          value={String(meta.publish_mode ?? "draft")}
          onChange={(e) => onChange({ ...meta, publish_mode: e.target.value })}
        >
          <option value="draft">草稿（draft）</option>
          <option value="freepublish">直接发布（freepublish）</option>
        </select>
      </label>
      {meta.publish_mode === "freepublish" && (
        <p className="text-xs text-honey-600">
          开启后审核通过执行会真实发布，请确认公众号后台设置
        </p>
      )}
      <label className="flex items-center gap-2 text-sm text-ink-700">
        <input
          type="checkbox"
          checked={Boolean(meta.need_open_comment)}
          onChange={(e) =>
            onChange({ ...meta, need_open_comment: e.target.checked })
          }
        />
        允许读者评论
      </label>
      <label className="flex items-center gap-2 text-sm text-ink-700">
        <input
          type="checkbox"
          checked={Boolean(meta.only_fans_can_comment)}
          onChange={(e) =>
            onChange({ ...meta, only_fans_can_comment: e.target.checked })
          }
        />
        仅关注者可评论
      </label>
    </>
  );
}

export default function Accounts() {
  const qc = useQueryClient();
  const { isAdmin, canWrite } = useAuth();
  const platformsQuery = usePlatforms();
  const specs = platformsQuery.data ?? FALLBACK_PLATFORMS;
  const [platform, setPlatform] = useState("wechat");
  const spec = specFor(platform, specs) ?? FALLBACK_PLATFORMS[0];
  const [name, setName] = useState("");
  const [credentials, setCredentials] = useState<Record<string, string>>({});
  const [meta, setMeta] = useState(defaultMeta("wechat"));
  const [message, setMessage] = useState<Feedback | null>(null);
  const [rowFeedback, setRowFeedback] = useState<RowFeedback | null>(null);
  const [editing, setEditing] = useState<{ id: string; name: string } | null>(
    null,
  );
  const [credentialFor, setCredentialFor] = useState("");
  const [credentialForm, setCredentialForm] = useState<Record<string, string>>(
    {},
  );
  const [metaFor, setMetaFor] = useState("");
  const [metaForm, setMetaForm] = useState<
    Record<string, string | number | boolean>
  >(defaultMeta("wechat"));
  const [revokingId, setRevokingId] = useState("");
  const [purgingId, setPurgingId] = useState("");
  const [loginSession, setLoginSession] = useState<{
    accountId: string;
    sessionId: string;
    qr: string;
  } | null>(null);
  const [sessionCheck, setSessionCheck] = useState<{
    accountId: string;
    valid: boolean;
    checkedAt: string;
  } | null>(null);

  const accounts = useQuery({
    queryKey: ["accounts"],
    queryFn: () => api<Account[]>("/accounts"),
  });

  const botLoginStatus = useQuery({
    queryKey: ["botLoginStatus", loginSession?.accountId, loginSession?.sessionId],
    queryFn: () =>
      api<BotLoginStatus>(
        `/accounts/${loginSession?.accountId}/bot-login/${loginSession?.sessionId}`,
      ),
    enabled: loginSession !== null,
    refetchInterval: (query) =>
      botLoginRefetchInterval(query.state.error, query.state.data?.state),
  });

  useEffect(() => {
    const state = botLoginStatus.data?.state;
    if (!loginSession || !isBotLoginTerminal(state)) return;
    qc.invalidateQueries({ queryKey: ["accounts"] });
    setLoginSession(null);
    setRowFeedback(
      state === "confirmed"
        ? { id: loginSession.accountId, kind: "ok", text: "扫码确认成功，会话已生效" }
        : {
            id: loginSession.accountId,
            kind: "error",
            text: "二维码已过期，请重新扫码登录",
          },
    );
  }, [botLoginStatus.data, loginSession, qc]);

  const create = useMutation({
    mutationFn: (payload: {
      platform: string;
      name: string;
      credential: Record<string, string>;
      meta: Record<string, string | number>;
    }) =>
      api<Account>("/accounts", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["accounts"] });
      setName("");
      setCredentials({});
      setMeta(defaultMeta(platform));
      setMessage({ kind: "ok", text: "账号已保存" });
    },
    onError: (err) => setMessage({ kind: "error", text: errorText(err) }),
  });

  const rename = useMutation({
    mutationFn: ({ id, newName }: { id: string; newName: string }) =>
      api<Account>(`/accounts/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ name: newName }),
      }),
    onSuccess: (_account, variables) => {
      qc.invalidateQueries({ queryKey: ["accounts"] });
      setEditing(null);
      setRowFeedback({
        id: variables.id,
        kind: "ok",
        text: "名称已更新",
      });
    },
    onError: (err, variables) =>
      setRowFeedback({
        id: variables.id,
        kind: "error",
        text: errorText(err),
      }),
  });

  const updateCredential = useMutation({
    mutationFn: ({
      id,
      credential,
    }: {
      id: string;
      credential: Record<string, string>;
    }) =>
      api<Account>(`/accounts/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ credential }),
      }),
    onSuccess: (_account, variables) => {
      qc.invalidateQueries({ queryKey: ["accounts"] });
      setCredentialFor("");
      setCredentialForm({});
      setRowFeedback({
        id: variables.id,
        kind: "ok",
        text: "凭据已更新",
      });
    },
    onError: (err, variables) =>
      setRowFeedback({
        id: variables.id,
        kind: "error",
        text: errorText(err),
      }),
  });

  const updateMeta = useMutation({
    mutationFn: ({
      id,
      meta,
    }: {
      id: string;
      meta: Record<string, string | number>;
    }) =>
      api<Account>(`/accounts/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ meta }),
      }),
    onSuccess: (_account, variables) => {
      qc.invalidateQueries({ queryKey: ["accounts"] });
      setMetaFor("");
      setRowFeedback({
        id: variables.id,
        kind: "ok",
        text: "公众号设置已更新",
      });
    },
    onError: (err, variables) =>
      setRowFeedback({
        id: variables.id,
        kind: "error",
        text: errorText(err),
      }),
  });

  const revoke = useMutation({
    mutationFn: (account: Account) =>
      api<void>(`/accounts/${account.id}`, { method: "DELETE" }),
    onSuccess: (_result, account) => {
      qc.invalidateQueries({ queryKey: ["accounts"] });
      if (editing?.id === account.id) setEditing(null);
      if (credentialFor === account.id) setCredentialFor("");
      setRevokingId("");
      setRowFeedback({
        id: account.id,
        kind: "ok",
        text: "账号已停用，凭据已销毁",
      });
    },
    onError: (err, account) =>
      setRowFeedback({
        id: account.id,
        kind: "error",
        text: errorText(err),
      }),
  });

  const purge = useMutation({
    mutationFn: (account: Account) =>
      api<void>(`/accounts/${account.id}/permanent`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["accounts"] });
      setPurgingId("");
    },
    onError: (err, account) =>
      setRowFeedback({
        id: account.id,
        kind: "error",
        text: errorText(err),
      }),
  });

  const startBotLogin = useMutation({
    mutationFn: (account: Account) =>
      api<BotLoginStart>(`/accounts/${account.id}/bot-login`, {
        method: "POST",
      }),
    onSuccess: (payload, account) => {
      setRowFeedback(null);
      setSessionCheck(null);
      setLoginSession({
        accountId: account.id,
        sessionId: payload.session_id,
        qr: qrDataUrl(payload.qr_png_base64),
      });
    },
    onError: (err, account) =>
      setRowFeedback({
        id: account.id,
        kind: "error",
        text: errorText(err),
      }),
  });

  const checkBotSession = useMutation({
    mutationFn: (account: Account) =>
      api<BotSessionStatus>(`/accounts/${account.id}/bot-session`),
    onSuccess: (payload, account) => {
      setSessionCheck({
        accountId: account.id,
        valid: payload.valid,
        checkedAt: payload.checked_at,
      });
      setRowFeedback(null);
      qc.invalidateQueries({ queryKey: ["accounts"] });
    },
    onError: (err, account) =>
      setRowFeedback({
        id: account.id,
        kind: "error",
        text: errorText(err),
      }),
  });

  const updateBrowserEnabled = useMutation({
    mutationFn: ({ account, enabled }: { account: Account; enabled: boolean }) =>
      api<Account>(`/accounts/${account.id}`, {
        method: "PATCH",
        body: JSON.stringify({ meta: { browser_enabled: enabled } }),
      }),
    onSuccess: (_updated, { account, enabled }) => {
      qc.invalidateQueries({ queryKey: ["accounts"] });
      setRowFeedback({
        id: account.id,
        kind: "ok",
        text: enabled ? "浏览器发布已开启" : "浏览器发布已关闭",
      });
    },
    onError: (err, { account }) =>
      setRowFeedback({
        id: account.id,
        kind: "error",
        text: errorText(err),
      }),
  });

  const probeComments = useMutation({
    mutationFn: (account: Account) =>
      api<CommentTest>("/wechat/comment-test", {
        method: "POST",
        body: JSON.stringify({}),
      }),
    onSuccess: (payload, account) => {
      qc.invalidateQueries({ queryKey: ["accounts"] });
      setRowFeedback({
        id: account.id,
        kind: payload.ok ? "ok" : "error",
        text: capabilityHint(payload.capability),
      });
    },
    onError: (err, account) =>
      setRowFeedback({
        id: account.id,
        kind: "error",
        text: wechatErrorText(err),
      }),
  });

  function selectPlatform(next: string) {
    setPlatform(next);
    setCredentials({});
    setMeta(defaultMeta(next));
    setMessage(null);
  }

  function submitCreate(event: FormEvent) {
    event.preventDefault();
    const trimmedName = name.trim();
    if (!trimmedName) {
      setMessage({ kind: "error", text: "请填写账号名称" });
      return;
    }
    for (const field of spec.credential_fields) {
      if (field.required && !(credentials[field.key] ?? "").trim()) {
        setMessage({ kind: "error", text: `请填写 ${field.label}` });
        return;
      }
    }
    if (
      platform === "wechat" &&
      !String(meta.thumb_media_id ?? "").trim()
    ) {
      setMessage({ kind: "error", text: "请填写封面素材 ID" });
      return;
    }
    setMessage(null);
    create.mutate({
      platform,
      name: trimmedName,
      credential: credentialPayload(spec.credential_fields, credentials),
      meta: metaPayload(platform, meta),
    });
  }

  function submitRename(event: FormEvent) {
    event.preventDefault();
    if (!editing) return;
    const nextName = editing.name.trim();
    if (!nextName) {
      setRowFeedback({ id: editing.id, kind: "error", text: "名称不能为空" });
      return;
    }
    setRowFeedback(null);
    rename.mutate({ id: editing.id, newName: nextName });
  }

  function submitCredential(event: FormEvent, accountSpec: PlatformSpec) {
    event.preventDefault();
    if (!credentialFor) return;
    for (const field of accountSpec.credential_fields) {
      if (field.required && !(credentialForm[field.key] ?? "").trim()) {
        setRowFeedback({
          id: credentialFor,
          kind: "error",
          text: `请填写 ${field.label}`,
        });
        return;
      }
    }
    setRowFeedback(null);
    updateCredential.mutate({
      id: credentialFor,
      credential: credentialPayload(
        accountSpec.credential_fields,
        credentialForm,
      ),
    });
  }

  function submitMeta(event: FormEvent, account: Account) {
    event.preventDefault();
    if (!String(metaForm.thumb_media_id ?? "").trim()) {
      setRowFeedback({ id: account.id, kind: "error", text: "请填写封面素材 ID" });
      return;
    }
    setRowFeedback(null);
    const payload = metaPayload("wechat", metaForm);
    // 表单不编辑留言能力；PATCH 只合并提交键，删掉它可保留探测结果，
    // 避免用表单打开时的旧值覆盖刚探测出的新值。
    delete payload.comment_capability;
    updateMeta.mutate({ id: account.id, meta: payload });
  }

  function revokeAccount(account: Account) {
    setRowFeedback(null);
    setRevokingId("");
    setPurgingId("");
    revoke.mutate(account);
  }

  const groups = specs
    .map((groupSpec) => ({
      spec: groupSpec,
      items: (accounts.data ?? []).filter(
        (account) => account.platform === groupSpec.key,
      ),
    }))
    .filter((group) => group.items.length > 0);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">发布账号</h1>
        <p className="mt-1 text-sm text-ink-500">
          同一平台可添加多个账号；凭据加密存储，响应只返回掩码。
        </p>
      </div>

      <div className="grid gap-6 lg:grid-cols-[400px_1fr]">
        {isAdmin && (
          <form
            className="space-y-3 self-start card p-5"
            onSubmit={submitCreate}
          >
            <h2 className="font-medium">添加账号</h2>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>平台</span>
              <select
                className="input text-ink-900"
                value={platform}
                onChange={(e) => selectPlatform(e.target.value)}
              >
                {specs.map((item) => (
                  <option key={item.key} value={item.key}>
                    {item.label} · {CAPABILITY_LABELS[item.capability]}
                  </option>
                ))}
              </select>
            </label>
            <p className="flex items-center gap-2 text-xs text-ink-500">
              <span
                className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${capabilityClass(spec.capability)}`}
              >
                {CAPABILITY_LABELS[spec.capability]}
              </span>
              {spec.note}
            </p>

            <label className="block space-y-1 text-sm text-ink-500">
              <span>账号名称 *</span>
              <input
                className="input text-ink-900"
                maxLength={100}
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如：主号"
              />
            </label>

            {spec.credential_fields.map((field) => (
              <label
                key={field.key}
                className="block space-y-1 text-sm text-ink-500"
              >
                <span>
                  {field.label}
                  {field.required ? " *" : ""}
                </span>
                <input
                  className="input text-ink-900"
                  type={field.secret ? "password" : "text"}
                  required={field.required}
                  value={credentials[field.key] ?? ""}
                  onChange={(e) =>
                    setCredentials((prev) => ({
                      ...prev,
                      [field.key]: e.target.value,
                    }))
                  }
                  placeholder={field.placeholder}
                />
              </label>
            ))}

            {platform === "wechat" && (
              <WechatMetaFields meta={meta} onChange={setMeta} />
            )}

            {platform === "toutiao" && (
              <label className="block space-y-1 text-sm text-ink-500">
                <span>作者（可选）</span>
                <input
                  className="input text-ink-900"
                  maxLength={64}
                  value={String(meta.author ?? "")}
                  onChange={(e) =>
                    setMeta({ ...meta, author: e.target.value })
                  }
                />
              </label>
            )}

            {spec.credential_fields.length === 0 && (
              <p className="text-xs text-ink-500">
                {spec.capability === "manual_export"
                  ? "该平台使用素材包导出，无需填写凭据。"
                  : "该平台接口待接入，可先保存账号。"}
              </p>
            )}

            {message && (
              <p
                className={
                  message.kind === "ok"
                    ? "text-sm text-brand-600"
                    : "text-sm text-coral-600"
                }
              >
                {message.text}
              </p>
            )}
            <button
              className="btn-primary w-full"
              disabled={create.isPending}
            >
              {create.isPending ? "保存中…" : "保存账号"}
            </button>
          </form>
        )}

        <section className="space-y-5">
          <h2 className="font-medium">已保存账号</h2>
          {accounts.isLoading && (
            <p className="text-sm text-ink-500">加载中…</p>
          )}
          {accounts.isError && (
            <InlineError>{errorText(accounts.error)}</InlineError>
          )}
          {accounts.isSuccess && groups.length === 0 && (
            <EmptyState
              title="还没有账号"
              hint="在左侧选择平台并填写凭据，保存后即可用于自动发布。"
            />
          )}
          {groups.map((group) => (
            <div key={group.spec.key} className="space-y-2">
              <h3 className="flex items-center gap-2 text-sm text-ink-500">
                {group.spec.label}
                <span className="text-xs text-ink-500">
                  {group.items.length} 个
                </span>
              </h3>
              {group.items.map((account) => {
                const accountSpec =
                  specFor(account.platform, specs) ?? group.spec;
                const active = account.status === "active";
                const commentLabel =
                  account.platform === "wechat"
                    ? commentCapabilityLabel(account.meta?.comment_capability)
                    : "";
                const commentTone =
                  account.meta?.comment_capability === "available"
                    ? "bg-mint-50 text-mint-700"
                    : account.meta?.comment_capability === "unavailable"
                      ? "bg-coral-50 text-coral-600"
                      : "bg-brand-50 text-ink-500";
                const feedback =
                  rowFeedback?.id === account.id ? rowFeedback : null;
                return (
                  <article
                    key={account.id}
                    className="card p-4"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <h4 className="font-medium">{account.name}</h4>
                        <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-500">
                          <span>{group.spec.label}</span>
                          <span
                            className={`inline-flex rounded-full px-2 py-0.5 font-medium ${capabilityClass(account.capability)}`}
                          >
                            {CAPABILITY_LABELS[
                              account.capability as Capability
                            ] ?? account.capability}
                          </span>
                          <span>{account.capability_note}</span>
                          {commentLabel && (
                            <span
                              className={`inline-flex rounded-full px-2 py-0.5 font-medium ${commentTone}`}
                            >
                              {commentLabel}
                            </span>
                          )}
                        </p>
                      </div>
                      <span
                        className={
                          active
                            ? "text-xs text-brand-600"
                            : "text-xs text-ink-500"
                        }
                      >
                        {statusLabel(account.status)}
                      </span>
                    </div>
                    <p className="mt-2 text-xs text-ink-500">
                      凭据：
                      <span className="ml-1 font-mono">
                        {account.credential_masked === "{}"
                          ? "无需凭据或已销毁"
                          : account.credential_masked}
                      </span>
                    </p>

                    {active && isBrowserPlatform(account.platform, specs) && (
                      <div className="mt-3 space-y-2 border-t border-line pt-3">
                        <p className="flex flex-wrap items-center gap-2 text-xs text-ink-500">
                          <span>浏览器会话：</span>
                          <i
                            className={`h-2 w-2 rounded-full ${sessionDotClass(account.meta?.browser_enabled)}`}
                          />
                          <span className="font-medium text-ink-700">
                            {browserEnabledSessionLabel(account.meta)}
                          </span>
                          {typeof account.meta?.session_expires_at === "string" &&
                            account.meta.session_expires_at && (
                              <span>会话到期 {account.meta.session_expires_at}</span>
                            )}
                        </p>
                        {canWrite && (
                          <div className="flex flex-wrap items-center gap-2">
                            <button
                              type="button"
                              className="rounded border border-line px-3 py-1.5 text-sm text-ink-700 hover:border-ink-300 disabled:opacity-50"
                              disabled={
                                checkBotSession.isPending &&
                                checkBotSession.variables?.id === account.id
                              }
                              onClick={() => {
                                setRowFeedback(null);
                                setSessionCheck(null);
                                checkBotSession.mutate(account);
                              }}
                            >
                              {checkBotSession.isPending &&
                              checkBotSession.variables?.id === account.id
                                ? "检查中…"
                                : "检查会话"}
                            </button>
                            {isAdmin && (
                              <button
                                type="button"
                                className="rounded border border-line px-3 py-1.5 text-sm text-ink-700 hover:border-ink-300 disabled:opacity-50"
                                disabled={
                                  startBotLogin.isPending &&
                                  startBotLogin.variables?.id === account.id
                                }
                                onClick={() => {
                                  setLoginSession(null);
                                  startBotLogin.mutate(account);
                                }}
                              >
                                {startBotLogin.isPending &&
                                startBotLogin.variables?.id === account.id
                                  ? "获取二维码…"
                                  : "扫码登录"}
                              </button>
                            )}
                          </div>
                        )}
                        {sessionCheck?.accountId === account.id && (
                          <p className="text-xs text-ink-500">
                            最近检查（{notificationAge(sessionCheck.checkedAt)}）：
                            <span
                              className={
                                sessionCheck.valid
                                  ? "font-medium text-mint-700"
                                  : "font-medium text-coral-600"
                              }
                            >
                              {sessionStatusLabel(sessionCheck.valid)}
                            </span>
                          </p>
                        )}
                        {isAdmin && (
                          <label className="flex items-center gap-2 text-sm text-ink-700">
                            <input
                              type="checkbox"
                              checked={account.meta?.browser_enabled === true}
                              disabled={
                                updateBrowserEnabled.isPending &&
                                updateBrowserEnabled.variables?.account.id ===
                                  account.id
                              }
                              onChange={(e) =>
                                updateBrowserEnabled.mutate({
                                  account,
                                  enabled: e.target.checked,
                                })
                              }
                            />
                            浏览器发布
                          </label>
                        )}
                        {loginSession?.accountId === account.id && (
                          <div className="flex flex-wrap items-start gap-3 rounded-lg border border-line bg-brand-50/40 p-3">
                            {loginSession.qr ? (
                              <img
                                src={loginSession.qr}
                                alt="登录二维码"
                                className="h-40 w-40 rounded-lg border border-line bg-white"
                              />
                            ) : (
                              <p className="text-xs text-ink-500">二维码加载中…</p>
                            )}
                            <div className="space-y-1 text-xs text-ink-500">
                              <p className="font-medium text-ink-700">
                                {botLoginStatus.isError
                                  ? "登录状态查询失败"
                                  : botLoginStateLabel(
                                      botLoginStatus.data?.state,
                                    )}
                              </p>
                              {botLoginStatus.isError ? (
                                <InlineError>
                                  {errorText(botLoginStatus.error)}，请重新获取二维码。
                                </InlineError>
                              ) : (
                                <p>
                                  请使用平台 App 扫码，确认后自动启用浏览器发布。
                                </p>
                              )}
                              <button
                                type="button"
                                className="rounded px-2 py-1 text-ink-500 hover:text-ink-900"
                                onClick={() => setLoginSession(null)}
                              >
                                取消
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    )}

                    {active && isAdmin && (
                      <div className="mt-3 flex flex-wrap gap-2">
                        <button
                          type="button"
                          className="rounded border border-line px-3 py-1.5 text-sm text-ink-700 hover:border-ink-300"
                          onClick={() => {
                            setEditing({
                              id: account.id,
                              name: account.name,
                            });
                            setCredentialFor("");
                            setMetaFor("");
                            setRowFeedback(null);
                          }}
                        >
                          重命名
                        </button>
                        {accountSpec.credential_fields.length > 0 && (
                          <button
                            type="button"
                            className="rounded border border-line px-3 py-1.5 text-sm text-ink-700 hover:border-ink-300"
                            onClick={() => {
                              setCredentialFor(account.id);
                              setCredentialForm({});
                              setEditing(null);
                              setMetaFor("");
                              setRowFeedback(null);
                            }}
                          >
                            更新凭据
                          </button>
                        )}
                        {account.platform === "wechat" && (
                          <button
                            type="button"
                            className="rounded border border-line px-3 py-1.5 text-sm text-ink-700 hover:border-ink-300"
                            onClick={() => {
                              setEditing(null);
                              setCredentialFor("");
                              setMetaFor(account.id);
                              setMetaForm(wechatMetaForm(account.meta));
                              setRowFeedback(null);
                            }}
                          >
                            编辑公众号设置
                          </button>
                        )}
                        {account.platform === "wechat" && (
                          <span className="inline-flex items-center gap-1">
                            <button
                              type="button"
                              className="rounded border border-line px-3 py-1.5 text-sm text-ink-700 hover:border-ink-300 disabled:opacity-50"
                              title="按租户最近一篇已记录的公众号文章检测"
                              disabled={
                                probeComments.isPending &&
                                probeComments.variables?.id === account.id
                              }
                              onClick={() => {
                                setRowFeedback(null);
                                probeComments.mutate(account);
                              }}
                            >
                              {probeComments.isPending &&
                              probeComments.variables?.id === account.id
                                ? "检测中…"
                                : "检测留言能力"}
                            </button>
                            <span className="text-xs text-ink-500">
                              按最近文章检测
                            </span>
                          </span>
                        )}
                        {revokingId === account.id ? (
                          <span className="flex flex-wrap items-center gap-2 rounded border border-coral-100 px-3 py-1.5 text-sm text-coral-600">
                            停用后凭据销毁且无法恢复
                            <button
                              type="button"
                              className="rounded bg-coral-600 px-2 py-1 text-xs font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                              disabled={revoke.isPending}
                              onClick={() => revokeAccount(account)}
                            >
                              {revoke.isPending ? "停用中…" : "确认停用"}
                            </button>
                            <button
                              type="button"
                              className="rounded px-2 py-1 text-xs text-ink-500 hover:text-ink-900"
                              onClick={() => setRevokingId("")}
                            >
                              取消
                            </button>
                          </span>
                        ) : (
                          <button
                            type="button"
                            className="rounded border border-coral-100 px-3 py-1.5 text-sm text-coral-600 hover:border-coral-100 disabled:opacity-50"
                            onClick={() => {
                              setRevokingId(account.id);
                              setEditing(null);
                              setCredentialFor("");
                              setMetaFor("");
                              setRowFeedback(null);
                            }}
                          >
                            停用
                          </button>
                        )}
                      </div>
                    )}

                    {!active && isAdmin && (
                      <div className="mt-3 flex flex-wrap gap-2">
                        {purgingId === account.id ? (
                          <span className="flex flex-wrap items-center gap-2 rounded border border-coral-100 px-3 py-1.5 text-sm text-coral-600">
                            删除后无法恢复，发布历史保留
                            <button
                              type="button"
                              className="rounded bg-coral-600 px-2 py-1 text-xs font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                              disabled={purge.isPending}
                              onClick={() => {
                                setRowFeedback(null);
                                purge.mutate(account);
                              }}
                            >
                              {purge.isPending ? "删除中…" : "确认删除"}
                            </button>
                            <button
                              type="button"
                              className="rounded px-2 py-1 text-xs text-ink-500 hover:text-ink-900"
                              onClick={() => setPurgingId("")}
                            >
                              取消
                            </button>
                          </span>
                        ) : (
                          <button
                            type="button"
                            className="rounded border border-coral-100 px-3 py-1.5 text-sm text-coral-600 hover:border-coral-600"
                            onClick={() => {
                              setPurgingId(account.id);
                              setRowFeedback(null);
                            }}
                          >
                            删除
                          </button>
                        )}
                      </div>
                    )}

                    {editing?.id === account.id && (
                      <form
                        className="mt-3 flex flex-wrap items-end gap-2 border-t border-line pt-3"
                        onSubmit={submitRename}
                      >
                        <label className="min-w-48 flex-1 space-y-1 text-sm text-ink-500">
                          <span>新名称</span>
                          <input
                            className="input text-ink-900"
                            maxLength={100}
                            required
                            value={editing.name}
                            onChange={(e) =>
                              setEditing({
                                ...editing,
                                name: e.target.value,
                              })
                            }
                          />
                        </label>
                        <button
                          className="btn-primary"
                          disabled={rename.isPending}
                        >
                          {rename.isPending ? "保存中…" : "保存"}
                        </button>
                        <button
                          type="button"
                          className="rounded border border-line px-4 py-2 text-sm text-ink-700"
                          onClick={() => setEditing(null)}
                        >
                          取消
                        </button>
                      </form>
                    )}

                    {metaFor === account.id && (
                      <form
                        className="mt-3 space-y-2 border-t border-line pt-3"
                        onSubmit={(event) => submitMeta(event, account)}
                      >
                        <p className="text-xs text-ink-500">
                          修改发布方式与评论开关（PATCH 仅合并提交项）。
                        </p>
                        <WechatMetaFields meta={metaForm} onChange={setMetaForm} />
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            className="btn-primary"
                            disabled={updateMeta.isPending}
                          >
                            {updateMeta.isPending ? "保存中…" : "保存设置"}
                          </button>
                          <button
                            type="button"
                            className="rounded border border-line px-4 py-2 text-sm text-ink-700"
                            onClick={() => setMetaFor("")}
                          >
                            取消
                          </button>
                        </div>
                      </form>
                    )}

                    {credentialFor === account.id && (
                      <form
                        className="mt-3 space-y-2 border-t border-line pt-3"
                        onSubmit={(event) =>
                          submitCredential(event, accountSpec)
                        }
                      >
                        <p className="text-xs text-ink-500">
                          更新凭据需填写该平台的全部凭据字段。
                        </p>
                        <div className="flex flex-wrap items-end gap-2">
                          {accountSpec.credential_fields.map((field) => (
                            <label
                              key={field.key}
                              className="min-w-48 flex-1 space-y-1 text-sm text-ink-500"
                            >
                              <span>{field.label}</span>
                              <input
                                className="input text-ink-900"
                                type={field.secret ? "password" : "text"}
                                required={field.required}
                                value={credentialForm[field.key] ?? ""}
                                onChange={(e) =>
                                  setCredentialForm((prev) => ({
                                    ...prev,
                                    [field.key]: e.target.value,
                                  }))
                                }
                              />
                            </label>
                          ))}
                          <button
                            className="btn-primary"
                            disabled={updateCredential.isPending}
                          >
                            {updateCredential.isPending ? "保存中…" : "保存"}
                          </button>
                          <button
                            type="button"
                            className="rounded border border-line px-4 py-2 text-sm text-ink-700"
                            onClick={() => {
                              setCredentialFor("");
                              setCredentialForm({});
                            }}
                          >
                            取消
                          </button>
                        </div>
                      </form>
                    )}

                    {feedback && (
                      <p
                        className={
                          feedback.kind === "ok"
                            ? "mt-3 text-sm text-brand-600"
                            : "mt-3 text-sm text-coral-600"
                        }
                      >
                        {feedback.text}
                      </p>
                    )}
                  </article>
                );
              })}
            </div>
          ))}
        </section>
      </div>
    </div>
  );
}
