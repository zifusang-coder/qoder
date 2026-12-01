export interface PreviewBody {
  status: "loading" | "ok" | "error";
  body: string;
}

export function needsBodyFetch(
  entry: PreviewBody | undefined,
  platform: string,
): boolean {
  return platform === "wechat" && entry === undefined;
}

export function previewBodyText(entry: PreviewBody | undefined): string {
  return entry?.status === "ok" ? entry.body : "";
}
