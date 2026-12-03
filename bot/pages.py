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

PUBLISH_PAGES = {
    "xiaohongshu": {
        "title_input": 'input[placeholder*="标题"]',
        "body_input": 'div[contenteditable="true"]',
        "media_input": 'input[type="file"]',
        "submit_button": 'button:has-text("发布")',
    },
    "channels": {
        "title_input": 'textarea[placeholder*="标题"]',
        "body_input": 'div[contenteditable="true"]',
        "media_input": 'input[type="file"]',
        "submit_button": 'button:has-text("发表")',
    },
    "kuaishou": {
        "title_input": 'input[placeholder*="标题"]',
        "body_input": 'div[contenteditable="true"]',
        "media_input": 'input[type="file"]',
        "submit_button": 'button:has-text("发布")',
    },
    "bilibili": {
        "title_input": 'input.input-title',
        "body_input": 'div[contenteditable="true"]',
        "media_input": 'input[type="file"]',
        "submit_button": 'button.submit-btn',
    },
}

SCANNED_HINT_SELECTOR = "text=已扫码，请在手机上确认"

LOGIN_WAIT_TIMEOUT_MS = 10_000


def qr_selector(platform: str) -> str:
    override = os.environ.get(f"QR_SELECTOR_{platform.upper()}")
    return override or QR_SELECTORS[platform]


def publish_selector(platform: str, key: str) -> str:
    """创作页表单选择器：环境变量 PUBLISH_SELECTOR_{平台}_{字段} 可覆盖。"""
    override = os.environ.get(f"PUBLISH_SELECTOR_{platform.upper()}_{key.upper()}")
    return override or PUBLISH_PAGES[platform][key]
