#!/usr/bin/env python3
"""模板示例脚本：演示 scripts/ 目录的用法。

约定：
- 模型直接调用脚本，不要把源码读进上下文窗口
- 脚本必须支持 --help
- 脚本应自包含、确定性、可复用
- 复杂工作流拆成多个小脚本，而不是一个大脚本
"""

import argparse
from datetime import datetime


def main() -> None:
    parser = argparse.ArgumentParser(description="模板示例：输出当前时间")
    parser.add_argument(
        "--format",
        default="%Y-%m-%d %H:%M:%S",
        help="时间格式，默认 %%Y-%%m-%%d %%H:%%M:%%S",
    )
    args = parser.parse_args()
    print(datetime.now().strftime(args.format))


if __name__ == "__main__":
    main()
