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
  const sorted = [...versions].sort((a, b) => b.version - a.version);
  const [b, setB] = useState<number>(sorted[0]?.version ?? 1);
  const older = sorted.find((item) => item.version < b);
  const [a, setA] = useState<number>(older?.version ?? b);
  const enabled = a !== b && a > 0 && b > 0;
  const diff = useQuery({
    queryKey: ["diff", contentId, a, b],
    queryFn: () =>
      api<VersionDiff>(`/contents/${contentId}/versions/${a}/diff/${b}`),
    enabled,
  });

  if (sorted.length < 2) {
    return <p className="text-sm text-ink-500">至少需要两个版本才能对比。</p>;
  }

  const rows = diffRows(diff.data?.segments ?? []);

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs text-ink-500">
        <label>
          旧版本
          <select
            className="ml-1 input text-sm text-ink-900"
            value={a}
            onChange={(event) => setA(Number(event.target.value))}
          >
            {sorted.map((item) => (
              <option key={item.id} value={item.version}>
                v{item.version}
              </option>
            ))}
          </select>
        </label>
        <label>
          新版本
          <select
            className="ml-1 input text-sm text-ink-900"
            value={b}
            onChange={(event) => setB(Number(event.target.value))}
          >
            {sorted.map((item) => (
              <option key={item.id} value={item.version}>
                v{item.version}
              </option>
            ))}
          </select>
        </label>
        {a === b && <span>请选择两个不同版本</span>}
      </div>
      {diff.isLoading && <p className="text-sm text-ink-500">对比加载中…</p>}
      {diff.isError && (
        <p className="text-sm text-coral-600">{errorText(diff.error)}</p>
      )}
      {diff.isSuccess && (
        <div className="max-h-72 overflow-auto rounded border border-line bg-white font-mono text-xs">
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
          {rows.length === 0 && <p className="p-2 text-ink-500">两个版本内容一致。</p>}
        </div>
      )}
    </div>
  );
}
