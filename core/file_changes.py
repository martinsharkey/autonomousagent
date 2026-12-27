"""Turn small edits in a proposal into whole-file changes the rest of the pipeline understands."""

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def expand_file_changes(
    file_changes: List[Dict[str, Any]], root: Path
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    """Replace each {"kind": "patch", "search", "replace"} with the resulting full file.

    A patch must match exactly one place, so an edit can never land somewhere unintended.
    Returns (changes, None) or (None, reason).
    """
    expanded = []
    for change in file_changes:
        if not isinstance(change, dict) or change.get("kind") != "patch":
            expanded.append(change)
            continue
        path = str(change.get("path") or "")
        search, replace = change.get("search"), change.get("replace")
        if not isinstance(search, str) or not search:
            return None, f"Patch for {path} has no search text"
        if not isinstance(replace, str):
            return None, f"Patch for {path} has no replace text"
        target = Path(root) / path
        if not path or not target.is_file():
            return None, f"Patch target {path} does not exist"
        text = target.read_text(encoding="utf-8")
        found = text.count(search)
        if found != 1:
            return (
                None,
                f"Patch search text found {found} times in {path}; it must match exactly once",
            )
        expanded.append({"path": path, "kind": "modify", "content": text.replace(search, replace)})
    return expanded, None


def new_code_without_tests(file_changes: Any, root: Path) -> List[str]:
    """New Python source files in a proposal that brings no test with it."""
    if not isinstance(file_changes, list):
        return []
    new_code, has_test = [], False
    for change in file_changes:
        if not isinstance(change, dict):
            continue
        path = str(change.get("path") or "")
        name = path.rsplit("/", 1)[-1]
        if path.startswith("tests/") and name.startswith("test_") and name.endswith(".py"):
            has_test = True
        elif (
            path.endswith(".py")
            and name != "__init__.py"
            and change.get("kind") not in ("delete", "patch")
            and not (Path(root) / path).exists()
        ):
            new_code.append(path)
    return [] if has_test else new_code
