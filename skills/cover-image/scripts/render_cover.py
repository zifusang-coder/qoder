"""占位脚本：cover-image 的真实渲染逻辑由后续任务实现并替换本文件。"""

import json
import sys


def main() -> None:
    print(
        json.dumps(
            {"error": "render_cover.py 尚未实现（后续任务接管本文件）"},
            ensure_ascii=False,
        )
    )
    sys.exit(1)


if __name__ == "__main__":
    main()
