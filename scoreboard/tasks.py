"""The tasks. Each one has a setup, a goal for the agent, a check, and a reference answer.

"blind" tasks can be planned from the goal alone. "needs_reading" tasks can only be
solved by using what a file says, which the plan-then-execute loop cannot yet do.
The reference answers exist so the tests can prove every check is passable.
"""

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Tuple

Check = Tuple[bool, str]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _python_says(workdir: Path, code: str, expected: str) -> Check:
    """Run agent-written Python in a separate process and compare what it prints."""
    try:
        run = subprocess.run(
            [sys.executable, "-I", "-B", "-c", f"import sys; sys.path.insert(0, '.')\n{code}"],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except subprocess.TimeoutExpired:
        return False, "timed out"
    got = run.stdout.strip()
    return got == expected, f"expected {expected!r}, got {got!r} {run.stderr.strip()[-200:]}"


def _json(path: Path):
    try:
        return json.loads(_read(path))
    except ValueError:
        return None


@dataclass(frozen=True)
class Task:
    id: str
    kind: str  # "blind" or "needs_reading"
    goal: str  # {w} is replaced with the task's folder, relative to the project root
    setup: Callable[[Path], None]
    check: Callable[[Path], Check]
    solve: Callable[[Path], None]


def _nothing(workdir: Path) -> None:
    pass


def _write(name: str, text: str) -> Callable[[Path], None]:
    def do(workdir: Path) -> None:
        (workdir / name).write_text(text, encoding="utf-8")

    return do


def _both(*steps: Callable[[Path], None]) -> Callable[[Path], None]:
    def do(workdir: Path) -> None:
        for step in steps:
            step(workdir)

    return do


CODEWORD = "heron-41"
SALES = "north,120\nsouth,80\neast,45\nwest,155\n"

TASKS = [
    Task(
        "create_file",
        "blind",
        "Create the file {w}/hello.txt containing exactly the word hello.",
        _nothing,
        lambda w: (_read(w / "hello.txt").strip() == "hello", "hello.txt should contain hello"),
        _write("hello.txt", "hello\n"),
    ),
    Task(
        "write_module",
        "blind",
        "Create the Python file {w}/greet.py with a function greet(name) that returns "
        "the string 'Hello, <name>!' for the given name.",
        _nothing,
        lambda w: _python_says(w, "import greet; print(greet.greet('Ada'))", "Hello, Ada!"),
        _write("greet.py", "def greet(name):\n    return f'Hello, {name}!'\n"),
    ),
    Task(
        "write_json",
        "blind",
        'Create the file {w}/settings.json holding a JSON object with "name" set to '
        '"council" and "agents" set to the number 3.',
        _nothing,
        lambda w: (
            _json(w / "settings.json") == {"name": "council", "agents": 3},
            "settings.json should be {name: council, agents: 3}",
        ),
        _write("settings.json", '{"name": "council", "agents": 3}'),
    ),
    Task(
        "two_files",
        "blind",
        "Create two files: {w}/a.txt containing the digit 1 and {w}/b.txt containing the digit 2.",
        _nothing,
        lambda w: (
            _read(w / "a.txt").strip() == "1" and _read(w / "b.txt").strip() == "2",
            "a.txt should hold 1 and b.txt should hold 2",
        ),
        _both(_write("a.txt", "1"), _write("b.txt", "2")),
    ),
    Task(
        "patch_text",
        "blind",
        "The file {w}/motto.txt contains the text 'slow and steady'. Change the word slow to quick "
        "and leave the rest as it is.",
        _write("motto.txt", "slow and steady\n"),
        lambda w: (_read(w / "motto.txt").strip() == "quick and steady", "motto should be changed"),
        _write("motto.txt", "quick and steady\n"),
    ),
    Task(
        "fix_bug",
        "needs_reading",
        "The function add in {w}/calc.py returns the wrong answer. Fix it so add(a, b) returns the sum.",
        _write("calc.py", "def add(a, b):\n    total = a - b\n    return total\n"),
        lambda w: _python_says(w, "import calc; print(calc.add(2, 3), calc.add(-1, 1))", "5 0"),
        _write("calc.py", "def add(a, b):\n    total = a + b\n    return total\n"),
    ),
    Task(
        "add_function",
        "needs_reading",
        "Add a function shout(text) to {w}/textutils.py that returns the text in upper case followed "
        "by an exclamation mark. Keep the existing function working.",
        _write("textutils.py", "def whisper(text):\n    return text.lower()\n"),
        lambda w: _python_says(
            w, "import textutils as t; print(t.shout('hi'), t.whisper('HI'))", "HI! hi"
        ),
        _write(
            "textutils.py",
            "def whisper(text):\n    return text.lower()\n\n\n"
            "def shout(text):\n    return text.upper() + '!'\n",
        ),
    ),
    Task(
        "update_json",
        "needs_reading",
        "In {w}/config.json change retries to 5. Keep every other setting exactly as it is.",
        _write("config.json", '{"retries": 3, "timeout": 10, "region": "eu-west"}'),
        lambda w: (
            _json(w / "config.json") == {"retries": 5, "timeout": 10, "region": "eu-west"},
            "only retries should change",
        ),
        _write("config.json", '{"retries": 5, "timeout": 10, "region": "eu-west"}'),
    ),
    Task(
        "find_codeword",
        "needs_reading",
        "The file {w}/notes.txt mentions a codeword. Write just that codeword into {w}/answer.txt.",
        _write(
            "notes.txt",
            f"Meeting moved to Tuesday.\nThe codeword is {CODEWORD}.\nBring the keys.\n",
        ),
        lambda w: (
            _read(w / "answer.txt").strip() == CODEWORD,
            "answer.txt should hold the codeword",
        ),
        _write("answer.txt", CODEWORD),
    ),
    Task(
        "sum_column",
        "needs_reading",
        "The file {w}/sales.csv has lines of the form region,amount. Write the total of all the "
        "amounts, as a plain number, into {w}/total.txt.",
        _write("sales.csv", SALES),
        lambda w: (_read(w / "total.txt").strip() == "400", "total.txt should hold 400"),
        _write("total.txt", "400"),
    ),
]
