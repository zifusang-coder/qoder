import { describe, expect, it } from "vitest";
import {
  ASSET_KIND_LABELS,
  assetRef,
  assetsQuery,
  formatAssetSize,
  insertAssetRef,
  parseAssetRefs,
} from "../assets";

const UUID = "3f7c2b1a-9d4e-4c5b-8a6f-0e1d2c3b4a59";

describe("assetRef", () => {
  it("wraps the id in the nm-asset protocol", () => {
    expect(assetRef("abc")).toBe("nm-asset:abc");
  });
});

describe("insertAssetRef", () => {
  it("appends a markdown image paragraph", () => {
    expect(insertAssetRef("正文", { id: "a1", title: "封面" })).toBe(
      "正文\n\n![封面](nm-asset:a1)\n",
    );
  });

  it("falls back to 素材 alt text and trims trailing blank lines", () => {
    expect(insertAssetRef("正文\n\n", { id: "a1", title: "" })).toBe(
      "正文\n\n![素材](nm-asset:a1)\n",
    );
  });

  it("inserts alone into an empty body", () => {
    expect(insertAssetRef("   ", { id: "a1", title: "图" })).toBe(
      "![图](nm-asset:a1)",
    );
  });
});

describe("parseAssetRefs", () => {
  it("extracts valid nm-asset refs and dedupes", () => {
    const body = `![a](nm-asset:${UUID}) ![b](nm-asset:${UUID}) ![c](https://x/y.png)`;
    expect(parseAssetRefs(body)).toEqual([`nm-asset:${UUID}`]);
  });

  it("ignores non-uuid ids", () => {
    expect(parseAssetRefs("![a](nm-asset:not-a-uuid)")).toEqual([]);
  });

  it("matches images with titles after the url", () => {
    expect(parseAssetRefs(`![a](nm-asset:${UUID} "标题")`)).toEqual([
      `nm-asset:${UUID}`,
    ]);
  });
});

describe("assetsQuery", () => {
  it("builds a query string with defaults", () => {
    expect(assetsQuery({})).toBe("/assets?sort=created_desc&page=1&page_size=24");
  });

  it("includes filters and omits blank values", () => {
    expect(
      assetsQuery({
        kind: "image",
        tag: "封面",
        q: "  图  ",
        sort: "created_asc",
        page: 2,
        pageSize: 12,
      }),
    ).toBe(
      "/assets?kind=image&tag=%E5%B0%81%E9%9D%A2&q=%E5%9B%BE&sort=created_asc&page=2&page_size=12",
    );
  });
});

describe("ASSET_KIND_LABELS", () => {
  it("uses the backend asset kind keys", () => {
    expect(Object.keys(ASSET_KIND_LABELS).sort()).toEqual([
      "audio",
      "doc",
      "image",
      "video",
    ]);
  });
});

describe("formatAssetSize", () => {
  it("formats bytes, kilobytes and megabytes", () => {
    expect(formatAssetSize(512)).toBe("512 B");
    expect(formatAssetSize(2048)).toBe("2.0 KB");
    expect(formatAssetSize(3 * 1024 * 1024)).toBe("3.0 MB");
  });
});
