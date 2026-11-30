#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression for Chromium 1228 screenshot hangs caused by virtual time."""

import importlib.util
from pathlib import Path


OPS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "panel_render_check", OPS / "panel_render_check.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def main():
    shot = Path("/tmp/panel-first-screen.png")
    wrapper = Path("/tmp/panel.html")
    args = module.screenshot_command(shot, wrapper)

    assert args[0] == f"--screenshot={shot}", args
    assert "--timeout=9000" in args, args
    assert "--virtual-time-budget=9000" not in args, args
    assert "--allow-file-access-from-files" in args, args
    assert args[-1] == wrapper.as_uri(), args

    print("panel shot timeout: PASS (screenshot uses real timeout, not virtual time)")


if __name__ == "__main__":
    main()
