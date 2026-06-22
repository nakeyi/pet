# -*- coding: utf-8 -*-

import argparse

from screen_agent.overlay import OverlayController
from screen_agent.server import run


def build_arg_parser():
    parser = argparse.ArgumentParser(description="启动屏幕采集服务")
    parser.add_argument(
        "--overlay",
        dest="overlay",
        action="store_true",
        default=True,
        help="启用可见桌宠悬浮层（默认开启）",
    )
    parser.add_argument(
        "--no-overlay",
        dest="overlay",
        action="store_false",
        help="关闭桌宠悬浮层，仅启动服务",
    )
    return parser


if __name__ == "__main__":
    args = build_arg_parser().parse_args()
    overlay = OverlayController(ui_enabled=bool(args.overlay))
    run(overlay_controller=overlay)
