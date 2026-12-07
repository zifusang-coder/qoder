import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../client";
import { diffRows, type VersionDiff } from "../review";
import { errorText, type Version } from "../types";

interface Props {
  contentId: string;
  versions: Version[];
}

export default function VersionDiffView({ contentId, versions }: Props) {
  const sorted = versions.map((item) => item.version).sort((x, y) => x - y);
  const [a, setA] = useState<number | null>(null);
  const [b, setB] = useState<number | null>(null);
  const effB = b ?? sorted.at(-1) ?? null;
  const effA = a ?? sorted.at(-2) ?? effB;
  const enabled = effA !== null && effB !== null && effA !== effB;
  const diff = useQuery({
    queryKey: ["diff", contentId, effA, effB],
    queryFn: () => {
      if (effA === null || effB === null) {
        throw new Error("缺少对比版本");
      }
      return api<VersionDiff>(
        `/contents/${contentId}/versions/${effA}/diff/${effB}`,
      );
    },
    enabled,
  });

  if (versions.length === 0) {
    return <p className="text-sm text-ink-500">加载版本…</p>;
  }

  if (sorted.length < 2) {
    return <p className="text-sm text-ink-500">至少需要两个版本才能对比。</p>;
  }

  const pick = (older: number, newer: number) => {
    setA(Math.min(older, newer));
    setB(Math.max(older, newer));
  };

  const validDiff =
    diff.data !== undefined &&
    diff.data.a === effA &&
    diff.data.b === effB
      ? diff.data
      : null;
  const rows = validDiff ? diffRows(validDiff.segments) : [];
  const allEqual = rows.length > 0 && rows.every((row) => row.kind === "equal");

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs text-ink-500">
        <label>
          旧版本
          <select
            className="ml-1 input text-sm text-ink-900"
            value={effA ?? ""}
            onChange={(event) => {
              const next = Number(event.target.value);
              pick(next, effB ?? next);
            }}
          >
            {sorted.map((version) => (
              <option key={version} value={version}>
                v{version}
              </option>
            ))}
          </select>
        </label>
        <label>
          新版本
          <select
            className="ml-1 input text-sm text-ink-900"
            value={effB ?? ""}
            onChange={(event) => {
              const next = Number(event.target.value);
              pick(effA ?? next, next);
            }}
          >
            {sorted.map((version) => (
              <option key={version} value={version}>
                v{version}
              </option>
            ))}
          </select>
        </label>
        {effA === effB && <span>请选择两个不同版本</span>}
      </div>
      {enabled && diff.isLoading && (
        <p className="text-sm text-ink-500">对比加载中…</p>
      )}
      {diff.isError && (
        <p className="text-sm text-coral-600">{errorText(diff.error)}</p>
      )}
      {validDiff && (
        <div className="max-h-72 overflow-auto rounded border border-line bg-white font-mono text-xs">
          {(allEqual || rows.length === 0) && (
            <p className="p-2 text-ink-500">两个版本内容一致。</p>
          )}
          {rows.map((row, index) => (
            <div
              key={index}
              className={
                row.kind === "insert"
                  ? "bg-brand-50 px-2 py-0.5 text-brand-700"
                  : row.kind === "delete"
                    ? "bg-coral-50 px-2 py-0.5 text-coral-700 line-through"
                    : "px-2 py-0.5 text-ink-700"
              }
            >
              <span className="mr-2 select-none text-ink-300">
                {row.oldLine ?? ""}/{row.newLine ?? ""}
              </span>
              {row.text || " "}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
