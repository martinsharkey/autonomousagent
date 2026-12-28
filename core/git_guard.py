"""Gates for anything the council does to the repository.

COUNCIL_ALLOW_GIT_WRITES=1  lets it create branches, push them and open pull requests.
COUNCIL_PUSH_TO_MAIN=1      additionally lets it merge and push straight to main.
The operator's stop command pauses both until the daemon restarts or resume_changes() runs.
"""

import os
import subprocess

_paused = False


def pause_changes() -> None:
    global _paused
    _paused = True


def resume_changes() -> None:
    global _paused
    _paused = False


def changes_paused() -> bool:
    return _paused


def git_writes_allowed() -> bool:
    return not _paused and os.getenv("COUNCIL_ALLOW_GIT_WRITES") == "1"


def main_pushes_allowed() -> bool:
    return git_writes_allowed() and os.getenv("COUNCIL_PUSH_TO_MAIN") == "1"


def describe_change_controls() -> str:
    """One line for the operator: what the council may currently do to the repository."""
    if _paused:
        return "paused by /stop until the daemon restarts"
    if main_pushes_allowed():
        return "on, merged and pushed straight to main"
    if git_writes_allowed():
        return "on, offered as pull requests"
    return "off (COUNCIL_ALLOW_GIT_WRITES is not set)"


def open_pull_request(repo_path, branch: str, title: str, body: str, base: str = "main") -> dict:
    """Open a pull request with the GitHub CLI. Never raises."""
    try:
        run = subprocess.run(
            [
                "gh",
                "pr",
                "create",
                "--base",
                base,
                "--head",
                branch,
                "--title",
                title,
                "--body",
                body,
            ],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except Exception as exc:
        return {"opened": False, "error": str(exc)}
    if run.returncode != 0:
        return {"opened": False, "error": (run.stderr or run.stdout).strip()[:500]}
    return {"opened": True, "url": run.stdout.strip().splitlines()[-1]}
