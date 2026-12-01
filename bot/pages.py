"""各平台登录页/创作中心 URL 与二维码选择器常量（选择器验收阶段校准）。"""

import os

BROWSER_PLATFORMS = ("xiaohongshu", "channels", "kuaishou", "bilibili")

LOGIN_PAGES = {
    "xiaohongshu": "https://creator.xiaohongshu.com/login",
    "channels": "https://channels.weixin.qq.com/login",
    "kuaishou": "https://cp.kuaishou.com/login",
    "bilibili": "https://member.bilibili.com/platform/login",
}

CREATOR_PAGES = {
    "xiaohongshu": "https://creator.xiaohongshu.com",
    "channels": "https://channels.weixin.qq.com",
    "kuaishou": "https://cp.kuaishou.com",
    "bilibili": "https://member.bilibili.com/platform/upload-manager",
}

DEFAULT_QR_SELECTOR = "img.qrcode"
QR_SELECTORS = {platform: DEFAULT_QR_SELECTOR for platform in BROWSER_PLATFORMS}

SCANNED_HINT_SELECTOR = "text=已扫码，请在手机上确认"

LOGIN_WAIT_TIMEOUT_MS = 10_000


def qr_selector(platform: str) -> str:
    override = os.environ.get(f"QR_SELECTOR_{platform.upper()}")
    return override or QR_SELECTORS[platform]
