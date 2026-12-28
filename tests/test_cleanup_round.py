"""Role goals do real work, nothing wipes uncommitted files, every module loads."""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent

IMPORT_ALL = """
import contextlib, importlib, io, os, sys
sys.path.insert(0, ".")
bad = []
for pkg in ("core", "agents", "tools", "governance"):
    for root, _, files in os.walk(pkg):
        for f in sorted(files):
            if f.endswith(".py") and f != "__init__.py":
                name = os.path.join(root, f)[:-3].replace(os.sep, ".")
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        importlib.import_module(name)
                except BaseException as e:
                    bad.append(f"{name}: {type(e).__name__}: {e}")
print("\\n".join(bad))
sys.exit(1 if bad else 0)
"""


def test_every_module_imports():
    run = subprocess.run([sys.executable, "-c", IMPORT_ALL], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout[-2000:]


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    git(clone, "config", "user.email", "t@example.com")
    git(clone, "config", "user.name", "t")
    (clone / "README.md").write_text("committed\n")
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "init")
    git(clone, "push", "-q", "origin", "HEAD:main")
    from core import auto_update, evolution, rollback
    for module in (auto_update, evolution, rollback):
        monkeypatch.setattr(module, "PROJECT_ROOT", clone)
    monkeypatch.setenv("COUNCIL_ALLOW_GIT_WRITES", "1")
    return SimpleNamespace(origin=origin, clone=clone, readme=clone / "README.md")


# --- role goals -------------------------------------------------------------

def role_goal(role, signal, description):
    return {"goal_id": "g-1", "description": description,
            "metadata": {"role": role, "signal": signal}}


def loop_with(goal):
    from core.agent_loop import get_agent_loop
    loop = get_agent_loop("beta_worker", 1)
    loop.goal_store = MagicMock()
    loop.goal_store.get_pending_goals.return_value = [goal]
    loop.planner = MagicMock()
    loop.planner.run_goal = AsyncMock(return_value={"status": "failed", "results": []})
    loop.planner.verify_goal = AsyncMock(return_value={"verified": False, "confidence": 0.9, "reason": "r"})
    return loop


async def test_janitor_goal_runs_the_cleanup_instead_of_planning():
    loop = loop_with(role_goal("janitor", "bloat_detected", "JANITOR: Clean up repository bloat."))
    done = {"mutations_deleted": 3, "loops_deleted": 2, "zero_byte_deleted": 0, "bytes_freed": 10}
    with patch("tools.repo_janitor.cleanup", return_value=done) as cleanup, \
         patch("core.agent_loop.send_council_message", AsyncMock()), \
         patch("core.agent_loop.log_trajectory"):
        await loop._select_and_execute_goal("c1", __import__("datetime").datetime.utcnow())
    cleanup.assert_called_once()
    loop.planner.run_goal.assert_not_called()
    status_call = loop.goal_store.update_goal_status.call_args_list[-1]
    assert status_call.args[1] == "completed"
    assert "3" in status_call.kwargs["result_summary"]


async def test_architect_goal_is_planned_with_the_repository_report():
    loop = loop_with(role_goal("architect", "design_review", "ARCHITECT: Conduct periodic design review."))
    with patch("tools.repo_janitor.generate_council_report", return_value="REPORT-MARKER"), \
         patch("core.agent_loop.send_council_message", AsyncMock()):
        await loop._select_and_execute_goal("c1", __import__("datetime").datetime.utcnow())
    assert "REPORT-MARKER" in loop.planner.run_goal.call_args.args[0]


def test_pending_goals_skip_work_assigned_to_another_agent(tmp_path):
    from core.goals import GoalStore
    store = GoalStore(db_path=str(tmp_path / "goals.db"))
    store.create_goal("for beta", source="role_dispatch:janitor", assigned_agent="beta_worker")
    store.create_goal("for anyone", source="human")
    seen = [g["description"] for g in store.get_pending_goals(limit=10, agent_name="autobot")]
    assert seen == ["for anyone"]
    assert len(store.get_pending_goals(limit=10, agent_name="beta_worker")) == 2
    assert len(store.get_pending_goals(limit=10)) == 2


# --- nothing wipes uncommitted work ------------------------------------------

def test_restore_returns_files_to_how_they_were_when_the_run_started(repo):
    from core import rollback
    repo.readme.write_text("my uncommitted work\n")
    ref = rollback.capture_snapshot({"saga_transactions": []}, "autobot")
    repo.readme.write_text("something the run broke\n")
    assert rollback.restore_snapshot(ref) is True
    assert repo.readme.read_text() == "my uncommitted work\n"
    assert not list(repo.clone.glob("rollback_snapshots/*.tar.gz"))


def test_giving_up_never_resets_the_working_tree(repo):
    from core import rollback
    repo.readme.write_text("my uncommitted work\n")
    with patch.object(rollback, "log_event"):
        rollback.compensate_node({"loop_count": 5, "saga_transactions": []})
    assert repo.readme.read_text() == "my uncommitted work\n"


def test_auto_update_leaves_uncommitted_work_alone(repo):
    from core import auto_update
    repo.readme.write_text("my uncommitted work\n")
    result = auto_update.pull_and_validate()
    assert result.get("action") == "no_change", result
    assert repo.readme.read_text() == "my uncommitted work\n"
    assert git(repo.clone, "stash", "list") == ""


def test_auto_update_never_discards_local_commits(repo, tmp_path):
    from core import auto_update
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(repo.origin), str(other))
    git(other, "config", "user.email", "o@example.com")
    git(other, "config", "user.name", "o")
    (other / "theirs.txt").write_text("x\n")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", "theirs")
    git(other, "push", "-q", "origin", "HEAD:main")
    (repo.clone / "mine.txt").write_text("y\n")
    git(repo.clone, "add", "-A")
    git(repo.clone, "commit", "-q", "-m", "mine")
    mine = git(repo.clone, "rev-parse", "HEAD")
    result = auto_update.pull_and_validate()
    assert result["success"] is False
    assert git(repo.clone, "rev-parse", "HEAD") == mine


def test_failed_file_mutation_reverts_only_its_own_files(repo):
    from core.evolution import Mutation, MutationType, get_evolution_engine
    repo.readme.write_text("my uncommitted work\n")
    change = [{"path": "tools/new_note.txt", "kind": "add", "content": "x\n"}]
    m = Mutation("autobot", MutationType.BEHAVIOR_CHANGE, "note", "test", {"file_changes": change}, 0.1, "low")
    with patch("core.council_git_identity.council_commit_args", side_effect=RuntimeError("boom")):
        result = get_evolution_engine()._apply_file_mutation(m, change, None)
    assert result["success"] is False
    assert repo.readme.read_text() == "my uncommitted work\n"
    assert not (repo.clone / "tools/new_note.txt").exists()
    assert git(repo.clone, "branch", "--show-current") == "main"


# --- settings that do something ----------------------------------------------

def test_prompt_change_is_not_dismissed_as_abstract():
    from core.evolution import MutationType, propose_mutation
    m = propose_mutation("autobot", MutationType.STRATEGY_EVOLUTION, "Sharpen the planning prompt",
                         "plans were vague", {"system_prompt": "You are Autobot. Plan in small steps."},
                         0.1, "low")
    assert "Abstract-only" not in (m.rejection_reason or "")


def test_settings_nothing_reads_are_still_rejected():
    from core.evolution import MutationStatus, MutationType, propose_mutation
    m = propose_mutation("autobot", MutationType.STRATEGY_EVOLUTION, "Be adaptive",
                         "vibes", {"strategy": "adaptive", "learning_rate": 0.1}, 0.1, "low")
    assert m.status == MutationStatus.REJECTED and "Abstract-only" in m.rejection_reason


def test_janitor_removes_old_snapshot_archives(tmp_path, monkeypatch):
    import os
    import time
    from tools import repo_janitor
    monkeypatch.setattr(repo_janitor, "PROJECT_ROOT", tmp_path)
    snapshots = tmp_path / "rollback_snapshots"
    snapshots.mkdir()
    old, new = snapshots / "old.tar.gz", snapshots / "new.tar.gz"
    old.write_bytes(b"x" * 10)
    new.write_bytes(b"x" * 10)
    three_days_ago = time.time() - 3 * 86400
    os.utime(old, (three_days_ago, three_days_ago))
    result = repo_janitor.cleanup()
    assert result["snapshots_deleted"] == 1
    assert not old.exists() and new.exists()
