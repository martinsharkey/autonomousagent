"""Self-changes go to a pull request, and the operator's stop really stops them."""
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A clone with its own 'origin', standing in for the project."""
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    git(clone, "config", "user.email", "t@example.com")
    git(clone, "config", "user.name", "t")
    (clone / "README.md").write_text("hi\n")
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "init")
    git(clone, "push", "-q", "origin", "HEAD:main")
    from core import evolution
    monkeypatch.setattr(evolution, "PROJECT_ROOT", clone)
    monkeypatch.setenv("COUNCIL_ALLOW_GIT_WRITES", "1")
    monkeypatch.delenv("COUNCIL_PUSH_TO_MAIN", raising=False)
    return SimpleNamespace(origin=origin, clone=clone)


def file_mutation():
    from core.evolution import Mutation, MutationType
    return Mutation(
        agent_name="autobot", mutation_type=MutationType.BEHAVIOR_CHANGE,
        description="add a note", rationale="test",
        proposed_changes={"file_changes": [
            {"path": "evidence/note.txt", "kind": "add", "content": "hello\n"}]},
        expected_improvement=0.1, risk_level="low")


def test_file_mutation_stays_on_its_branch_for_testing(repo):
    from core.evolution import get_evolution_engine
    m = file_mutation()
    main_before = git(repo.origin, "rev-parse", "main")
    result = get_evolution_engine()._apply_file_mutation(
        m, m.proposed_changes["file_changes"], None)
    assert result["success"], result
    assert result["merged_to_main"] is False
    # the change is in the working tree, so the test gate sees it
    assert git(repo.clone, "branch", "--show-current") == result["branch"]
    assert (repo.clone / "evidence/note.txt").exists()
    # nothing is published until the gate has passed
    assert git(repo.origin, "branch", "--list") == "* main"


def test_promotion_opens_a_pull_request_and_leaves_main_alone(repo):
    from core.evolution import get_evolution_engine
    engine, m = get_evolution_engine(), file_mutation()
    main_before = git(repo.origin, "rev-parse", "main")
    applied = engine._apply_file_mutation(m, m.proposed_changes["file_changes"], None)
    with patch("core.git_guard.open_pull_request",
               return_value={"opened": True, "url": "https://example.invalid/pr/1"}) as pr:
        promoted = engine._promote_mutation(m, {})
    assert promoted["promoted"] is True
    assert promoted["pull_request"] == "https://example.invalid/pr/1"
    assert pr.call_args.args[1] == applied["branch"]
    assert "evidence/note.txt" in git(repo.origin, "ls-tree", "-r", "--name-only", applied["branch"])
    assert git(repo.clone, "branch", "--show-current") == "main"
    assert not (repo.clone / "evidence/note.txt").exists()
    assert git(repo.origin, "rev-parse", "main") == main_before


def test_rollback_returns_to_main(repo):
    from core.evolution import get_evolution_engine
    engine, m = get_evolution_engine(), file_mutation()
    engine._apply_file_mutation(m, m.proposed_changes["file_changes"], None)
    engine._rollback_mutation(m)
    assert git(repo.clone, "branch", "--show-current") == "main"


def test_direct_pushes_to_main_need_their_own_switch(monkeypatch):
    from core.git_guard import main_pushes_allowed
    monkeypatch.setenv("COUNCIL_ALLOW_GIT_WRITES", "1")
    monkeypatch.delenv("COUNCIL_PUSH_TO_MAIN", raising=False)
    assert not main_pushes_allowed()
    monkeypatch.setenv("COUNCIL_PUSH_TO_MAIN", "1")
    assert main_pushes_allowed()


def test_roadmap_sync_makes_no_commit_without_the_main_switch(repo, monkeypatch):
    from core import roadmap_sync
    monkeypatch.setattr(roadmap_sync, "PROJECT_ROOT", repo.clone)
    (repo.clone / "MUTATIONS_ROADMAP.md").write_text("x\n")
    head = git(repo.clone, "rev-parse", "HEAD")
    roadmap_sync._git_push_roadmap("m1", "promoted")
    assert git(repo.clone, "rev-parse", "HEAD") == head


async def test_stop_command_pauses_changes(monkeypatch):
    from council_daemon import CouncilDaemon
    from core.git_guard import git_writes_allowed, changes_paused
    monkeypatch.setenv("COUNCIL_ALLOW_GIT_WRITES", "1")
    assert git_writes_allowed()
    await CouncilDaemon._stop_autonomy_handler(SimpleNamespace())
    assert changes_paused()
    assert not git_writes_allowed()


def test_paused_engine_does_not_implement():
    from core.evolution import get_evolution_engine, MutationStatus
    from core.git_guard import pause_changes
    engine, m = get_evolution_engine(), file_mutation()
    m.status = MutationStatus.APPROVED
    engine.mutations[m.mutation_id] = m
    pause_changes()
    with patch.object(engine, "_apply_mutation") as apply:
        result = engine.implement_mutation(m.mutation_id)
    apply.assert_not_called()
    assert result["success"] is False and "paused" in result["error"]
    assert m.status == MutationStatus.APPROVED


@pytest.mark.parametrize("level,risk,allowed", [
    ("limited", "low", True), ("limited", "medium", False),
    ("safe", "low", False), ("full", "high", True),
])
def test_council_only_implements_what_the_autonomy_level_allows(level, risk, allowed):
    from core.agent_loop import council_may_implement
    from core.autonomy_levels import get_autonomy_controller, AutonomyLevel
    controller = get_autonomy_controller()
    before = controller.current_level
    try:
        controller.set_level(AutonomyLevel(level))
        assert council_may_implement(risk) is allowed
    finally:
        controller.set_level(before)


def test_operator_can_approve_what_the_council_already_approved():
    from core.evolution import get_evolution_engine, MutationStatus
    engine, m = get_evolution_engine(), file_mutation()
    m.status = MutationStatus.APPROVED
    engine.mutations[m.mutation_id] = m
    with patch.object(engine, "implement_mutation", return_value={"success": True}) as run:
        assert engine.approve_mutation(m.mutation_id, "human_telegram") is True
    run.assert_called_once()


def test_new_python_module_is_import_checked_under_its_real_name(repo, monkeypatch):
    from core.evolution import get_evolution_engine, Mutation, MutationType
    monkeypatch.syspath_prepend(str(repo.clone))
    change = [{"path": "evidence/happy_copy.py", "kind": "create", "content": "X = 1\n"}]
    m = Mutation("autobot", MutationType.BEHAVIOR_CHANGE, "add module", "test",
                 {"file_changes": change}, 0.1, "low")
    result = get_evolution_engine()._apply_file_mutation(m, change, None)
    assert result["success"], result
    assert "import_warnings" not in result


def test_implementation_that_passes_the_gate_is_reported_as_success():
    from core.evolution import get_evolution_engine, MutationStatus
    engine, m = get_evolution_engine(), file_mutation()
    m.status = MutationStatus.APPROVED
    engine.mutations[m.mutation_id] = m
    with patch.object(engine, "_apply_mutation", return_value={"success": True}), \
         patch("core.saga_test.run_saga_for_mutation", return_value={"passed": True}), \
         patch.object(engine, "_run_tests_after_mutation", return_value={"passed": True}), \
         patch.object(engine, "_promote_mutation", return_value={"promoted": True}):
        result = engine.implement_mutation(m.mutation_id)
    assert result["success"] is True, result
    assert m.status == MutationStatus.PROMOTED


def test_gate_runs_pytest_and_reports_its_result():
    from core.evolution import get_evolution_engine
    done = SimpleNamespace(returncode=0, stdout="ok", stderr="")
    with patch("subprocess.run", return_value=done) as run:
        result = get_evolution_engine()._run_tests_after_mutation("m1")
    assert result["passed"] is True, result
    assert "pytest" in run.call_args.args[0]


def test_rolled_back_implementation_is_not_reported_as_success():
    from core.evolution import get_evolution_engine, MutationStatus
    engine, m = get_evolution_engine(), file_mutation()
    m.status = MutationStatus.APPROVED
    engine.mutations[m.mutation_id] = m
    with patch.object(engine, "_apply_mutation", return_value={"success": True}), \
         patch("core.saga_test.run_saga_for_mutation", return_value={"passed": True}), \
         patch.object(engine, "_run_tests_after_mutation", return_value={"passed": False, "errors": "boom"}), \
         patch.object(engine, "_rollback_mutation", return_value={"rolled_back": True}):
        result = engine.implement_mutation(m.mutation_id)
    assert m.status == MutationStatus.ROLLED_BACK
    assert result["success"] is False
