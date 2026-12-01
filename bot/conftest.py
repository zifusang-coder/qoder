import sys
from pathlib import Path

# bot/ 是仓库根下的独立包，与 backend/ 共用同一 uv 环境；
# 从 backend 运行 `uv run pytest ../bot` 时把仓库根加入 sys.path。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
