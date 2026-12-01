import { describe, expect, it } from "vitest";
import {
  mappingIssue,
  parseCsvHeader,
  previewHeadline,
} from "../importProfiles";

const valid = { content_id: "内容ID", captured_at: "日期", views: "阅读" };

describe("导入模板映射校验", () => {
  it("接受常见映射", () => {
    expect(mappingIssue(valid)).toBe("");
    expect(mappingIssue({ title: "标题", captured_at: "日期" })).toBe("");
  });

  it("拒绝空映射、未知目标、缺标识与重复列", () => {
    expect(mappingIssue({})).toBe("映射不能为空");
    expect(mappingIssue({ ...valid, heat: "热度" })).toContain(
      "不支持的映射目标",
    );
    expect(mappingIssue({ views: "阅读", captured_at: "日期" })).toContain(
      "内容 ID",
    );
    expect(mappingIssue({ content_id: "ID", views: "阅读" })).toContain("日期");
    expect(
      mappingIssue({ content_id: "列", title: "列", captured_at: "日期" }),
    ).toContain("不能重复");
  });
});

describe("CSV 表头解析", () => {
  it("去掉 BOM、支持引号与空单元格", () => {
    expect(parseCsvHeader("\uFEFF内容ID,日期,\"阅读 量\"\r\n1,2,3")).toEqual([
      "内容ID",
      "日期",
      "阅读 量",
    ]);
    expect(parseCsvHeader('a,"b""c",')).toEqual(["a", 'b"c']);
  });
});

describe("预览摘要", () => {
  it("空表与有数据两种文案", () => {
    expect(
      previewHeadline({
        rows_total: 0,
        rows_valid: 0,
        rows_invalid: 0,
        errors: [],
        sample: [],
      }),
    ).toBe("CSV 没有数据行");
    expect(
      previewHeadline({
        rows_total: 3,
        rows_valid: 2,
        rows_invalid: 1,
        errors: ["x"],
        sample: [],
      }),
    ).toBe("共 3 行，可导入 2 行，问题 1 行");
  });
});
