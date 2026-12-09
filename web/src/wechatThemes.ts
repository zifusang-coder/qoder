export interface WechatThemeTokens {
  fontSize: string;
  lineHeight: string;
  color: string;
  headingColor: string;
  blockquoteBg: string;
  codeBg: string;
  imageRadius: string;
  sectionPadding: string;
  paragraphSpacing: string;
  firstLineIndent: string;
  blockquoteStyle: "bar" | "card";
  dividerStyle: "line" | "dashed" | "none";
  imageShadow: "none" | "soft";
  captionFontSize: string;
  captionColor: string;
  followGuide: "off" | "on";
  followGuideText: string;
  showQr: "off" | "on";
  showRelatedPosts: "off" | "on";
  relatedPostsTitle: string;
}

export type PartialThemeTokens = Partial<WechatThemeTokens>;

export interface WechatTheme {
  key: string;
  name: string;
  tokens: PartialThemeTokens;
}

// Byte-identical to the former STYLES constants in wechat.ts; any change here
// alters default 公众号 rendering output. New tokens default to their former
// hard-coded behaviour so components stay off and the body output is unchanged.
export const DEFAULTS: WechatThemeTokens = {
  fontSize: "15px",
  lineHeight: "1.85",
  color: "#374151",
  headingColor: "#111827",
  blockquoteBg: "#f8fafc",
  codeBg: "#f3f4f6",
  imageRadius: "8px",
  sectionPadding: "",
  paragraphSpacing: "16px",
  firstLineIndent: "0",
  blockquoteStyle: "bar",
  dividerStyle: "line",
  imageShadow: "none",
  captionFontSize: "",
  captionColor: "",
  followGuide: "off",
  followGuideText: "",
  showQr: "off",
  showRelatedPosts: "off",
  relatedPostsTitle: "往期推荐",
};

export function resolveTokens(tokens?: PartialThemeTokens): WechatThemeTokens {
  return { ...DEFAULTS, ...(tokens ?? {}) };
}

export const BUILTIN_THEMES: WechatTheme[] = [
  { key: "default", name: "默认", tokens: {} },
  { key: "minimal", name: "极简", tokens: { fontSize: "14px", lineHeight: "2", color: "#374151", headingColor: "#111827", blockquoteBg: "#fafafa", codeBg: "#f5f5f5" } },
  { key: "tech", name: "科技", tokens: { color: "#1e293b", headingColor: "#0f766e", blockquoteBg: "#ecfeff", codeBg: "#e0f2fe", imageRadius: "6px" } },
  { key: "art", name: "文艺", tokens: { fontSize: "15px", lineHeight: "2", color: "#44403c", headingColor: "#7c2d12", blockquoteBg: "#fef3c7", codeBg: "#fde68a", imageRadius: "14px" } },
  { key: "academic", name: "学术", tokens: { fontSize: "15px", lineHeight: "1.9", color: "#1f2937", headingColor: "#374151", blockquoteBg: "#f1f5f9", codeBg: "#e2e8f0", imageRadius: "4px" } },
  { key: "poster", name: "海报", tokens: { fontSize: "16px", lineHeight: "1.8", color: "#111827", headingColor: "#0f172a", blockquoteBg: "#e0e7ff", codeBg: "#c7d2fe", imageRadius: "16px" } },
];
