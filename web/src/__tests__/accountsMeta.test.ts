import { describe, expect, it } from "vitest";

import {
  commentCapabilityLabel,
  metaPayload,
  wechatMetaForm,
} from "../pages/Accounts";
import { absoluteAssetUrl } from "../assets";
import { wechatErrorCodeText } from "../wechatComments";

describe("wechat meta payload", () => {
  it("includes publish_mode only when set", () => {
    const draft = metaPayload("wechat", {
      thumb_media_id: "t",
      publish_mode: "draft",
    });
    expect(draft.publish_mode).toBe("draft");
    const empty = metaPayload("wechat", { thumb_media_id: "t" });
    expect("publish_mode" in empty).toBe(false);
    const blank = metaPayload("wechat", {
      thumb_media_id: "t",
      publish_mode: "   ",
    });
    expect("publish_mode" in blank).toBe(false);
  });

  it("trims publish_mode before sending it", () => {
    const payload = metaPayload("wechat", {
      thumb_media_id: "t",
      publish_mode: " freepublish ",
    });
    expect(payload.publish_mode).toBe("freepublish");
  });

  it("round-trips only legal comment_capability values", () => {
    for (const value of ["unknown", "available", "unavailable"]) {
      const payload = metaPayload("wechat", {
        thumb_media_id: "t",
        comment_capability: value,
      });
      expect(payload.comment_capability).toBe(value);
    }
  });

  it("omits empty or unknown comment_capability so PATCH keeps the stored value", () => {
    for (const value of ["", "   ", "granted"]) {
      const payload = metaPayload("wechat", {
        thumb_media_id: "t",
        comment_capability: value,
      });
      expect("comment_capability" in payload).toBe(false);
    }
  });

  it("keeps the other wechat meta fields unchanged", () => {
    const payload = metaPayload("wechat", {
      thumb_media_id: " t ",
      author: " 作者 ",
      need_open_comment: true,
      only_fans_can_comment: false,
      publish_mode: "freepublish",
      comment_capability: "available",
    });
    expect(payload).toEqual({
      thumb_media_id: "t",
      author: "作者",
      need_open_comment: 1,
      only_fans_can_comment: 0,
      publish_mode: "freepublish",
      comment_capability: "available",
    });
  });

  it("initializes the wechat edit form from stored account meta", () => {
    const form = wechatMetaForm({
      thumb_media_id: "t",
      author: "作者",
      need_open_comment: 1,
      only_fans_can_comment: 0,
      publish_mode: "freepublish",
      comment_capability: "available",
      browser_enabled: true,
      session_expires_at: "2026-12-10T00:00:00Z",
    });
    expect(form).toEqual({
      thumb_media_id: "t",
      author: "作者",
      need_open_comment: 1,
      only_fans_can_comment: 0,
      publish_mode: "freepublish",
      comment_capability: "available",
    });
  });

  it("falls back to draft publish mode when stored meta is missing", () => {
    expect(wechatMetaForm(null).publish_mode).toBe("draft");
  });

  it("normalizes a blank or unknown publish_mode to draft", () => {
    expect(wechatMetaForm({ publish_mode: "" }).publish_mode).toBe("draft");
    expect(wechatMetaForm({ publish_mode: "review" }).publish_mode).toBe(
      "draft",
    );
    expect(wechatMetaForm({ publish_mode: "freepublish" }).publish_mode).toBe(
      "freepublish",
    );
  });
});

describe("comment capability label", () => {
  it("maps the backend capability values to row labels", () => {
    expect(commentCapabilityLabel("available")).toBe("留言可用");
    expect(commentCapabilityLabel("unavailable")).toBe("留言不可用");
    expect(commentCapabilityLabel("unknown")).toBe("留言待确认");
  });

  it("renders nothing for empty or unrecognised values", () => {
    expect(commentCapabilityLabel("")).toBe("");
    expect(commentCapabilityLabel("   ")).toBe("");
    expect(commentCapabilityLabel("granted")).toBe("");
    expect(commentCapabilityLabel(undefined)).toBe("");
  });
});

describe("absoluteAssetUrl", () => {
  it("turns the relative signed preview url into an absolute http(s) url", () => {
    expect(
      absoluteAssetUrl(
        "/api/assets/files/signed?token=a",
        "https://app.example",
      ),
    ).toBe("https://app.example/api/assets/files/signed?token=a");
  });

  it("keeps already absolute http(s) urls", () => {
    expect(
      absoluteAssetUrl("https://cdn.example/qr.png", "https://app.example"),
    ).toBe("https://cdn.example/qr.png");
  });

  it("returns an empty string for blank or unsupported urls", () => {
    expect(absoluteAssetUrl("", "https://app.example")).toBe("");
    expect(absoluteAssetUrl("   ", "https://app.example")).toBe("");
    expect(absoluteAssetUrl("javascript:alert(1)", "https://app.example")).toBe(
      "",
    );
    // Protocol-relative urls stay rejected, mirroring the render sanitizer.
    expect(
      absoluteAssetUrl("//evil.example/qr.png", "https://app.example"),
    ).toBe("");
  });
});

describe("wechat error code text", () => {
  it("maps known error codes to actionable copy", () => {
    expect(wechatErrorCodeText("wechat_metrics_denied")).toBe(
      "公众号接口权限不足，请在公众号后台确认接口权限",
    );
  });

  it("falls back to generic copy without leaking raw exception text", () => {
    expect(wechatErrorCodeText("wechat_metrics_failed")).toBe(
      "公众号接口调用失败，请稍后重试",
    );
    expect(wechatErrorCodeText("internal_traceback_boom")).toBe(
      "公众号数据刷新失败，请稍后重试",
    );
    expect(wechatErrorCodeText(null)).toBe("");
  });
});
