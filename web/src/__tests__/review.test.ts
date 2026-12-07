import { describe, expect, it } from "vitest";
import {
  applyImageFiles,
  diffRows,
  groupThreads,
  locateAnchor,
  nextStatuses,
  statusActionLabel,
  unresolvedCount,
  type Anchor,
  type CommentItem,
} from "../review";

function comment(overrides: Partial<CommentItem>): CommentItem {
  return {
    id: "c1",
    content_id: "ct1",
    version: 1,
    parent_id: null,
    body: "意见",
    anchor: null,
    effective_anchor: null,
    anchor_status: "lost",
    author_name: "Tester",
    is_guest: false,
    resolved_at: null,
    created_at: "2026-12-06T08:00:00Z",
    ...overrides,
  };
}

const anchor: Anchor = {
  start: 2,
  end: 6,
  quote: "目标句子",
  prefix: "开头",
  suffix: "结尾",
};

describe("locateAnchor", () => {
  it("returns exact when offsets still match", () => {
    expect(locateAnchor("开头目标句子结尾", anchor)).toEqual({
      start: 2,
      end: 6,
      status: "exact",
    });
  });

  it("finds a shifted quote inside the local window", () => {
    expect(locateAnchor("新增内容开头目标句子结尾", anchor)).toEqual({
      start: 6,
      end: 10,
      status: "shifted",
    });
  });

  it("finds a unique quote anywhere in the body", () => {
    // 引文前面还有 2 个字的 prefix「开头」，因此 moved 位置是 502 而不是 500。
    const moved = locateAnchor("前".repeat(500) + "开头目标句子结尾", anchor);
    expect(moved).toEqual({ start: 502, end: 506, status: "moved" });
  });

  it("marks lost when quote is missing or duplicated outside window", () => {
    expect(locateAnchor("完全不同的正文", anchor).status).toBe("lost");
    expect(
      locateAnchor("x".repeat(500) + "目标句子" + "y".repeat(500) + "目标句子", anchor)
        .status,
    ).toBe("lost");
  });

  it("handles null anchor", () => {
    expect(locateAnchor("正文", null)).toEqual({
      start: null,
      end: null,
      status: "lost",
    });
  });
});

describe("groupThreads", () => {
  it("groups one-level replies under their parent", () => {
    const top = comment({ id: "top" });
    const reply = comment({ id: "reply", parent_id: "top" });
    const orphan = comment({ id: "orphan", parent_id: "missing" });
    const threads = groupThreads([top, reply, orphan]);
    expect(threads).toHaveLength(1);
    expect(threads[0].comment.id).toBe("top");
    expect(threads[0].replies.map((item) => item.id)).toEqual(["reply"]);
  });

  it("counts unresolved top-level comments only", () => {
    const items = [
      comment({ id: "a" }),
      comment({ id: "b", resolved_at: "2026-12-06T09:00:00Z" }),
      comment({ id: "c", parent_id: "a" }),
    ];
    expect(unresolvedCount(items)).toBe(1);
  });
});

describe("applyImageFiles", () => {
  it("rewrites only known local image refs", () => {
    const body =
      "![封面](images/a.png)\n![远程](https://x/y.png)\n![图](images/a.png \"标题\")";
    const output = applyImageFiles(body, { "images/a.png": "/signed/a" });
    expect(output).toContain("![封面](/signed/a)");
    expect(output).toContain("https://x/y.png");
    expect(output).toContain('![图](/signed/a "标题")');
  });
});

describe("nextStatuses", () => {
  it("mirrors the backend transition table", () => {
    expect(nextStatuses("draft")).toEqual(["in_review"]);
    expect(nextStatuses("in_review")).toEqual(["approved"]);
    expect(nextStatuses("approved")).toEqual(["in_review"]);
    expect(nextStatuses("published")).toEqual([]);
  });
});

describe("statusActionLabel", () => {
  it("labels the approved to in_review transition as 退回", () => {
    expect(statusActionLabel("approved", "in_review")).toBe("退回");
  });

  it("labels the forward transitions by their target", () => {
    expect(statusActionLabel("draft", "in_review")).toBe("提交审稿");
    expect(statusActionLabel("in_review", "approved")).toBe("标记通过");
  });
});

describe("diffRows", () => {
  it("flattens segments into line rows", () => {
    const rows = diffRows([
      {
        op: "equal",
        old_start: 1,
        old_end: 1,
        new_start: 1,
        new_end: 1,
        old_lines: ["标题"],
        new_lines: ["标题"],
      },
      {
        op: "replace",
        old_start: 2,
        old_end: 2,
        new_start: 2,
        new_end: 2,
        old_lines: ["旧句"],
        new_lines: ["新句"],
      },
      {
        op: "insert",
        old_start: 3,
        old_end: 2,
        new_start: 3,
        new_end: 3,
        old_lines: [],
        new_lines: ["新增"],
      },
    ]);
    expect(rows.map((row) => [row.kind, row.text])).toEqual([
      ["equal", "标题"],
      ["delete", "旧句"],
      ["insert", "新句"],
      ["insert", "新增"],
    ]);
    expect(rows[0].oldLine).toBe(1);
    expect(rows[3].newLine).toBe(3);
  });
});
