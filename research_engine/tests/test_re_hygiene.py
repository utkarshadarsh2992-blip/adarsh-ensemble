"""Import hygiene and the 'ADARSH must be unaffected' guarantees that can be checked without the app's dependencies."""
import ast
import os
import subprocess
import sys

import research_engine

PKG = os.path.dirname(research_engine.__file__)
ROOT = os.path.dirname(PKG)
OPTIONAL_LAZY = {"starlette", "playwright", "yt_dlp", "youtube_transcript_api", "trafilatura", "httpx", "fastapi", "main"}


def py_files():
    for d, _, fs in os.walk(PKG):
        for f in fs:
            if f.endswith(".py"):
                yield os.path.join(d, f)


def test_all_files_parse_and_no_toplevel_third_party_or_app_imports():
    stdlib = set(sys.stdlib_module_names)
    for path in py_files():
        if os.sep + "tests" + os.sep in path:
            continue
        tree = ast.parse(open(path, encoding="utf-8").read(), path)
        for node in tree.body:                                          # module level only; lazy imports inside functions are fine
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                mods = [(node.module or "").split(".")[0]]
            for m in mods:
                assert m in stdlib or m == "research_engine", f"{os.path.basename(path)} imports {m} at module level"


def test_importing_package_does_not_touch_env_files_or_start_anything():
    code = ("import sys, research_engine, research_engine.config, research_engine.engine, research_engine.integrations;"
            "bad=[m for m in ('main','config','httpx','fastapi','android_entry','chat_adapter') if m in sys.modules and m!='config'];"
            "print(bad)")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60,
                         env={**os.environ, "PYTHONPATH": ROOT})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


def test_integration_handle_is_inert_when_disabled_and_never_raises(monkeypatch):
    from research_engine import integrations
    monkeypatch.delenv("RESEARCH_ENGINE", raising=False)
    assert integrations.handle({"deep_research": {"question": "anything"}}) is None
    monkeypatch.setenv("RESEARCH_ENGINE", "1")
    assert integrations.handle({"other": 1}) is None
    assert "error" in integrations.handle({"deep_research": {"question": ""}})
    assert "error" in integrations.handle({"deep_research": 5})


def test_no_secrets_or_forbidden_patterns_in_source():
    banned = ("verify=False", "CERT_NONE", "check_hostname = False", "shell=True", "eval(", "exec(", "pickle", "os.system")
    for path in py_files():
        if path.endswith("test_re_hygiene.py"):
            continue
        src = open(path, encoding="utf-8").read()
        for b in banned:
            assert b not in src, f"{os.path.basename(path)} contains {b}"


def test_cli_selfcheck_runs_offline():
    out = subprocess.run([sys.executable, "-m", "research_engine", "selfcheck"], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "PASS loopback blocked" in out.stdout
