import { describe, expect, it } from "vitest";
import {
  CELL_ACTIVE,
  CELL_DONE,
  CELL_FAILED,
  CELL_PENDING,
  STAGE_COLUMNS,
  STAGE_COLUMN_LABELS,
  failureColumn,
  matrixCellClass,
  stageCellClass,
  targetStage,
  type StageJob,
} from "../distribution";

function job(overrides: Partial<StageJob> = {}): StageJob {
  return { status: "draft", ...overrides };
}

describe("targetStage", () => {
  it.each<[string, string]>([
    ["draft", "draft"],
    ["prechecking", "checks"],
    ["precheck_failed", "failed"],
    ["awaiting_review", "review"],
    ["approved", "review"],
    ["publishing", "published"],
    ["published", "published"],
    ["exporting", "published"],
    ["exported", "published"],
    ["publish_failed", "failed"],
    ["export_failed", "failed"],
    ["cancelled", "cancelled"],
  ])("status %s -> %s", (status, expected) => {
    expect(targetStage(job({ status }))).toBe(expected);
  });

  it("maps published with metrics data to the data stage", () => {
    expect(targetStage(job({ status: "published", has_data: true }))).toBe(
      "data",
    );
    expect(targetStage(job({ status: "exported", has_data: true }))).toBe(
      "data",
    );
  });

  it("keeps the stage published when the bot awaits confirmation", () => {
    expect(targetStage(job({ status: "published" }))).toBe("published");
  });

  it("falls back to checks for unknown statuses like the backend", () => {
    expect(targetStage(job({ status: "whatever" }))).toBe("checks");
    expect(targetStage(job())).toBe("draft");
  });
});

describe("matrixCellClass", () => {
  it("colors in-flight stages active, terminal stages done", () => {
    expect(matrixCellClass("checks")).toBe(CELL_ACTIVE);
    expect(matrixCellClass("draft")).toBe(CELL_ACTIVE);
    expect(matrixCellClass("review")).toBe(CELL_ACTIVE);
    expect(matrixCellClass("published")).toBe(CELL_DONE);
    expect(matrixCellClass("data")).toBe(CELL_DONE);
  });

  it("colors failures coral and cancellations grey", () => {
    expect(matrixCellClass("failed")).toBe(CELL_FAILED);
    expect(matrixCellClass("cancelled")).toBe(CELL_PENDING);
  });
});

describe("stageCellClass", () => {
  it("marks passed columns done, the current column by stage, later columns pending", () => {
    expect(stageCellClass("checks", "review")).toBe(CELL_DONE);
    expect(stageCellClass("draft", "review")).toBe(CELL_DONE);
    expect(stageCellClass("review", "review")).toBe(CELL_ACTIVE);
    expect(stageCellClass("published", "review")).toBe(CELL_PENDING);
    expect(stageCellClass("data", "review")).toBe(CELL_PENDING);
  });

  it("marks earlier columns done once data has arrived", () => {
    expect(stageCellClass("published", "data")).toBe(CELL_DONE);
    expect(stageCellClass("data", "data")).toBe(CELL_DONE);
  });

  it("fails at the checks column for precheck failures and later stays pending", () => {
    expect(stageCellClass("checks", "failed", "checks")).toBe(CELL_FAILED);
    expect(stageCellClass("draft", "failed", "checks")).toBe(CELL_PENDING);
    expect(stageCellClass("review", "failed", "checks")).toBe(CELL_PENDING);
  });

  it("keeps earlier columns done when publishing fails", () => {
    expect(stageCellClass("checks", "failed", "published")).toBe(CELL_DONE);
    expect(stageCellClass("draft", "failed", "published")).toBe(CELL_DONE);
    expect(stageCellClass("review", "failed", "published")).toBe(CELL_DONE);
    expect(stageCellClass("published", "failed", "published")).toBe(
      CELL_FAILED,
    );
    expect(stageCellClass("data", "failed", "published")).toBe(CELL_PENDING);
  });

  it("renders every column grey for cancelled targets", () => {
    for (const column of STAGE_COLUMNS) {
      expect(stageCellClass(column, "cancelled")).toBe(CELL_PENDING);
    }
  });
});

describe("failureColumn", () => {
  it("places precheck failures at checks and the rest at publish", () => {
    expect(failureColumn("precheck_failed")).toBe("checks");
    expect(failureColumn("publish_failed")).toBe("published");
    expect(failureColumn("export_failed")).toBe("published");
  });
});

describe("stage column metadata", () => {
  it("declares the five matrix columns in pipeline order", () => {
    expect(STAGE_COLUMNS).toEqual([
      "checks",
      "draft",
      "review",
      "published",
      "data",
    ]);
    expect(STAGE_COLUMN_LABELS).toEqual({
      checks: "检查",
      draft: "草稿",
      review: "审批",
      published: "发布",
      data: "数据",
    });
  });
});
