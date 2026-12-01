#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression for empty panel snapshots during consecutive gate runs."""

import importlib.util
import json
import sys
import tempfile
from pathlib import Path


OPS = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("panel_render_check", OPS / "panel_render_check.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class FakeProc:
    def __init__(self, stdout, stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def fake_dom(value):
    return ('<html><body><pre id="panel-mirror">'
            + json.dumps(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            + '</pre><script>"' + value["secret"] + '"</script></body></html>')


def main():
    snapshot = {"secret": "only-in-mirror", "stateLabel": "ok"}
    assert module.panel_snapshot_from_dom(fake_dom(snapshot)) == snapshot
    assert module.panel_snapshot_from_dom(
        '<pre id="panel-mirror">{"broken":</pre>') == {}
    # 脚本里的同名字段不能冒充 iframe 渲染结果。
    assert module.panel_snapshot_from_dom(
        '<script>var x = {"secret":"in-script"}</script>') == {}

    calls = []
    outputs = [
        FakeProc("<html><body>loading</body></html>", "first profile locked", 1),
        FakeProc(fake_dom(snapshot), "", 0),
    ]

    def fake_run(candidate, workdir, args, profile=None):
        calls.append((candidate, profile))
        return outputs[len(calls) - 1]

    original = module._run
    module._run = fake_run
    try:
        with tempfile.TemporaryDirectory(prefix="panel-render-retry-test-") as raw:
            workdir = Path(raw)
            got, dom, proc = module.render_panel_snapshot(
                ["/fake/chrome-a", "/fake/chrome-b"], workdir,
                ["--dump-dom", "file:///panel.html"], "测试")
    finally:
        module._run = original

    assert got == snapshot, got
    assert proc is outputs[1]
    assert "only-in-mirror" in dom
    assert [path for path, _ in calls] == ["/fake/chrome-a", "/fake/chrome-b"]
    assert calls[0][1] == workdir / "panel-render-profile-00"
    assert calls[1][1] == workdir / "panel-render-profile-01"

    # 所有候选都空快照时必须继续返回空，不能靠放宽断言制造绿灯。
    failed_calls = []

    def fake_fail(candidate, workdir, args, profile=None):
        failed_calls.append(candidate)
        return FakeProc("<html><body>blank</body></html>", "crashed", 1)

    module._run = fake_fail
    try:
        with tempfile.TemporaryDirectory(prefix="panel-render-retry-fail-") as raw:
            got, _, proc = module.render_panel_snapshot(
                ["/fake/a", "/fake/b"], Path(raw), ["--dump-dom"], "测试")
    finally:
        module._run = original

    assert got == {}
    assert proc.returncode == 1
    assert failed_calls == ["/fake/a", "/fake/b"]
    print("panel render snapshot retry: PASS (empty-then-success + all-empty fail-closed)")


if __name__ == "__main__":
    main()
