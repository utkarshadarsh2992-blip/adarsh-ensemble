#!/usr/bin/env python3
"""Preflight dependency and environment doctor for the @Knowledgee_hubs 5-skill studio."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def _check_bin(name):
    path = shutil.which(name)
    return {'available': bool(path), 'path': path}


def _check_py(pkg):
    spec = importlib.util.find_spec(pkg)
    return {'available': spec is not None}


def run_doctor():
    binaries = {b: _check_bin(b) for b in ('ffmpeg', 'ffprobe', 'fc-match', 'node')}
    python_deps = {
        'PIL': _check_py('PIL'),
        'numpy': _check_py('numpy'),
        'faster_whisper': _check_py('faster_whisper'),
        'playwright': _check_py('playwright'),
    }
    whisper_dir = os.environ.get('WHISPER_MODEL_DIR', '').strip()
    whisper_cache = {
        'env_var': whisper_dir or None,
        'exists': bool(whisper_dir and Path(whisper_dir).is_dir()),
    }
    three_ok = False
    try:
        r = subprocess.run(['node', '-e', 'import("three").then(()=>process.exit(0)).catch(()=>process.exit(1))'],
                           capture_output=True, timeout=10)
        three_ok = (r.returncode == 0)
    except (OSError, subprocess.SubprocessError):
        three_ok = False
    required_ok = all(binaries[b]['available'] for b in ('ffmpeg', 'ffprobe', 'fc-match')) and python_deps['PIL']['available']
    return {
        'ok': required_ok,
        'python': sys.version.split()[0],
        'binaries': binaries,
        'python_deps': python_deps,
        'whisper_model_cache': whisper_cache,
        'node_three': {'available': three_ok, 'pinned_version': '0.180.0'},
    }


def main():
    report = run_doctor()
    print(json.dumps(report, indent=2))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
