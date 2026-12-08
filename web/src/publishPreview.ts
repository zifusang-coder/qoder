import { parseAssetRefs } from "./assets";
import { applyImageFiles } from "./review";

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

export async function resolvePreviewBody(
  body: string,
  fetchUrls: (refs: string[]) => Promise<Record<string, string>>,
): Promise<string> {
  const refs = parseAssetRefs(body);
  if (refs.length === 0) return body;
  try {
    const urls = await fetchUrls(refs);
    return applyImageFiles(body, urls);
  } catch {
    return body;
  }
}
