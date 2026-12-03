import { describe, expect, it } from "vitest";
import {
  CELL_ACTIVE,
  CELL_AWAIT,
  CELL_DONE,
  CELL_FAILED,
  CELL_PENDING,
  STAGE_COLUMNS,
  STAGE_COLUMN_LABELS,
  detailNeedsPoll,
  failureColumn,
  matrixCellClass,
  stageCellClass,
  targetStage,
  type DistributionDetail,
  type DistributionTargetDetail,
  type StageJob,
  type TargetJob,
} from "../distribution";

function job(overrides: Partial<StageJob> = {}): StageJob {
  return { status: "draft", ...overrides };
}

function botJob(overrides: Partial<TargetJob> = {}): TargetJob {
  return {
    id: "job-1",
    status: "published",
    stage: "published",
    checks: {},
    bot_state: "",
    bot_screenshot: "",
    error: "",
    attempts: 1,
    scheduled_at: null,
    published_at: null,
    external_id: "",
    external_url: "",
    ...overrides,
  };
}

function detailTarget(bot: TargetJob | null): DistributionTargetDetail {
  return {
    platform: "xhs",
    platform_label: "小红书",
    account_id: "acc-1",
    account: null,
    job_id: bot?.id ?? "job-1",
    status: "published",
    stage: "published",
    error_code: "",
    job: bot,
  };
}

function distributionDetail(
  overrides: Partial<DistributionDetail> = {},
): DistributionDetail {
  return {
    id: "task-1",
    content_id: "content-1",
    content_version: 1,
    title: "标题",
    status: "succeeded",
    summary: {},
    created_by: "user-1",
    created_at: "2026-11-30T00:00:00Z",
    targets: [],
    ...overrides,
  };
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

  it("keeps the done stage once the browser bot has confirmed the publish", () => {
    expect(targetStage(job({ status: "published" }))).toBe("published");
    expect(
      targetStage(job({ status: "published", bot_state: "confirmed" })),
    ).toBe("published");
  });

  it("falls back to checks for unknown statuses like the backend", () => {
    expect(targetStage(job({ status: "whatever" }))).toBe("checks");
    expect(targetStage(job())).toBe("draft");
  });
});

describe("awaiting_confirm intermediate stage", () => {
  it("maps jobs parked in the platform draft box to awaiting_confirm instead of done", () => {
    expect(
      targetStage(job({ status: "published", bot_state: "awaiting_confirm" })),
    ).toBe("awaiting_confirm");
    expect(
      targetStage(job({ status: "exported", bot_state: "awaiting_confirm" })),
    ).toBe("awaiting_confirm");
  });

  it("colors the awaiting-confirmation cell amber, not green", () => {
    expect(matrixCellClass("awaiting_confirm")).toBe(CELL_AWAIT);
    expect(matrixCellClass("awaiting_confirm")).not.toBe(CELL_DONE);
  });

  it("keeps earlier columns done, the publish column amber and data pending", () => {
    expect(stageCellClass("checks", "awaiting_confirm")).toBe(CELL_DONE);
    expect(stageCellClass("draft", "awaiting_confirm")).toBe(CELL_DONE);
    expect(stageCellClass("review", "awaiting_confirm")).toBe(CELL_DONE);
    expect(stageCellClass("published", "awaiting_confirm")).toBe(CELL_AWAIT);
    expect(stageCellClass("data", "awaiting_confirm")).toBe(CELL_PENDING);
  });
});

describe("detailNeedsPoll", () => {
  it("polls while the task is running or still a draft", () => {
    expect(detailNeedsPoll(distributionDetail({ status: "running" }))).toBe(
      true,
    );
    expect(detailNeedsPoll(distributionDetail({ status: "draft" }))).toBe(
      true,
    );
  });

  it("keeps polling a succeeded task while a browser target awaits confirmation", () => {
    const awaiting = distributionDetail({
      status: "succeeded",
      targets: [detailTarget(botJob({ bot_state: "awaiting_confirm" }))],
    });
    expect(detailNeedsPoll(awaiting)).toBe(true);
  });

  it("stops polling once every browser target is confirmed or terminal", () => {
    const settled = distributionDetail({
      status: "succeeded",
      targets: [
        detailTarget(botJob({ bot_state: "confirmed" })),
        detailTarget(botJob({ bot_state: "failed" })),
        detailTarget(null),
      ],
    });
    expect(detailNeedsPoll(settled)).toBe(false);
    expect(detailNeedsPoll(distributionDetail())).toBe(false);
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
