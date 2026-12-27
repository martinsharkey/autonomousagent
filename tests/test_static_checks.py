"""Catch code that cannot run: syntax errors and names that are never defined."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_no_syntax_errors_or_undefined_names():
    check = subprocess.run(
        [sys.executable, "-m", "flake8", "core", "agents", "tools", "governance",
         "--select=E9,F63,F7,F82"],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert check.returncode == 0, check.stdout + check.stderr


async def test_self_correction_prompt_can_be_built():
    from core.react import build_self_correction_prompt
    prompt = build_self_correction_prompt(
        "Alpha", {"error_type": "ValueError", "error_message": "boom", "context": {"a": 1}}, ["t1"])
    assert "ValueError" in prompt and "boom" in prompt
