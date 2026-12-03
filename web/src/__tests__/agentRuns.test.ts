import { describe, expect, it } from "vitest";
import {
  batchDeleteSummary,
  deletableRunIds,
  type BatchDeleteResult,
} from "../agent";

const viewer = { id: "u1", role: "editor" } as const;
const admin = { id: "u9", role: "admin" } as const;

describe("deletableRunIds", () => {
  it("returns nothing without a viewer", () => {
    expect(
      deletableRunIds(
        [{ id: "r1", status: "succeeded", user_id: "u1" }],
        null,
      ),
    ).toEqual([]);
  });

  it("keeps only the viewer's terminal runs", () => {
    const ids = deletableRunIds(
      [
        { id: "done", status: "succeeded", user_id: "u1" },
        { id: "failed", status: "failed", user_id: "u1" },
        { id: "running", status: "running", user_id: "u1" },
        { id: "peer", status: "succeeded", user_id: "u2" },
      ],
      viewer,
    );
    expect(ids).toEqual(["done", "failed"]);
  });

  it("lets admins include other people's terminal runs", () => {
    const ids = deletableRunIds(
      [
        { id: "mine", status: "cancelled", user_id: "u9" },
        { id: "peer", status: "succeeded", user_id: "u2" },
        { id: "peer-live", status: "queued", user_id: "u2" },
      ],
      admin,
    );
    expect(ids).toEqual(["mine", "peer"]);
  });
});

describe("batchDeleteSummary", () => {
  it("reports only the count when nothing failed", () => {
    const result: BatchDeleteResult = { deleted: ["a", "b"], failed: [] };
    expect(batchDeleteSummary(result)).toBe("已删除 2 条");
  });

  it("merges repeated failure reasons into one hint", () => {
    const result: BatchDeleteResult = {
      deleted: ["a"],
      failed: [
        { id: "b", reason: "agent_run_active" },
        { id: "c", reason: "agent_run_active" },
        { id: "d", reason: "forbidden" },
      ],
    };
    expect(batchDeleteSummary(result)).toBe(
      "已删除 1 条，3 条未删除（运行尚未结束、无权限）",
    );
  });

  it("passes through reasons it does not recognise", () => {
    const result: BatchDeleteResult = {
      deleted: [],
      failed: [{ id: "x", reason: "server_boom" }],
    };
    expect(batchDeleteSummary(result)).toBe("已删除 0 条，1 条未删除（server_boom）");
  });
});
