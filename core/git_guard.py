"""Gate for anything that pushes, merges, resets or restores the working tree."""
import os


def git_writes_allowed() -> bool:
    return os.getenv("COUNCIL_ALLOW_GIT_WRITES") == "1"
