"""Self-change proposals can make small edits, and are judged by tests, not by wording."""
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    git(clone, "config", "user.email", "t@example.com")
    git(clone, "config", "user.name", "t")
    (clone / "tools").mkdir()
    (clone / "tools" / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "init")
    git(clone, "push", "-q", "origin", "HEAD:main")
    from core import evolution
    monkeypatch.setattr(evolution, "PROJECT_ROOT", clone)
    monkeypatch.setenv("COUNCIL_ALLOW_GIT_WRITES", "1")
    return SimpleNamespace(clone=clone, calc=clone / "tools" / "calc.py")


PATCH = {"path": "tools/calc.py", "kind": "patch", "search": "a - b", "replace": "a + b"}


def mutation(changes, approved_by="council"):
    from core.evolution import Mutation, MutationType
    m = Mutation("autobot", MutationType.BEHAVIOR_CHANGE, "edit", "test", {"file_changes": changes}, 0.1, "low")
    m.approved_by = approved_by
    return m


# --- small edits --------------------------------------------------------------

def test_patch_becomes_the_whole_new_file(repo):
    from core.file_changes import expand_file_changes
    expanded, error = expand_file_changes([PATCH], repo.clone)
    assert error is None
    assert expanded == [{"path": "tools/calc.py", "kind": "modify",
                         "content": "def add(a, b):\n    return a + b\n"}]


@pytest.mark.parametrize("change,problem", [
    ({**PATCH, "search": "not in the file"}, "found 0 times"),
    ({**PATCH, "search": "a"}, "times"),
    ({**PATCH, "path": "tools/missing.py"}, "does not exist"),
    ({**PATCH, "search": ""}, "search"),
])
def test_patch_that_does_not_match_exactly_once_is_refused(repo, change, problem):
    from core.file_changes import expand_file_changes
    expanded, error = expand_file_changes([change], repo.clone)
    assert expanded is None and problem in error


def test_applying_a_patch_edits_the_file_on_its_branch(repo):
    from core.evolution import get_evolution_engine
    result = get_evolution_engine()._apply_file_mutation(mutation([PATCH]), [PATCH], None)
    assert result["success"], result
    assert repo.calc.read_text() == "def add(a, b):\n    return a + b\n"
    assert git(repo.clone, "branch", "--show-current").startswith("mutation/")


def test_patch_that_breaks_the_syntax_is_blocked_before_anything_changes(repo):
    from core.evolution import get_evolution_engine
    bad = {**PATCH, "replace": "a +"}
    result = get_evolution_engine()._apply_file_mutation(mutation([bad]), [bad], None)
    assert result["success"] is False and result.get("safety_blocked")
    assert repo.calc.read_text() == "def add(a, b):\n    return a - b\n"
    assert git(repo.clone, "branch", "--show-current") == "main"


# --- the safety gate really runs ------------------------------------------------

@pytest.mark.parametrize("kind", ["create", "add", "edit", "modify", "patch"])
def test_gate_refuses_denied_paths_whatever_the_kind(kind):
    from core.mutation_safety_gate import check_mutation_safety
    changes = {"file_changes": [{"path": ".env", "kind": kind, "content": "X=1"}]}
    assert check_mutation_safety(changes)[0] is False
    assert check_mutation_safety({"proposed_changes": changes})[0] is False


def test_critical_files_wait_for_the_operator(repo):
    from core.agent_loop import council_may_implement
    from core.evolution import get_evolution_engine
    change = [{"path": "core/planning.py", "kind": "create",
               "content": open("core/planning.py").read() + "\n# note\n"}]
    assert council_may_implement("low", {"file_changes": change}) is False
    engine = get_evolution_engine()
    blocked = engine._apply_file_mutation(mutation(change, "council"), change, None)
    assert blocked["success"] is False and "operator" in blocked["safety_reason"]
    allowed = engine._apply_file_mutation(mutation(change, "human_telegram"), change, None)
    assert not allowed.get("safety_blocked"), allowed


# --- the proposer can read before it edits ------------------------------------

async def test_proposer_can_ask_to_read_a_file_and_then_patch_it():
    from core import mutation_proposer
    first = {"read_first": "tools/validate_data.py", "description": "look first"}
    second = {
        "mutation_type": "tool_addition", "description": "Tighten validate_data",
        "rationale": "clearer", "risk_level": "low", "expected_improvement": 0.1,
        "proposed_changes": {"file_changes": [{
            "path": "tools/validate_data.py", "kind": "patch",
            "search": "Validate if DataFrame contains all required columns.",
            "replace": "Check that the DataFrame has every required column."}]},
    }
    replies = [first, second]
    seen = []

    async def route(messages, **kwargs):
        seen.append(messages[-1]["content"])
        return {"choices": [{"message": {"content": json.dumps(replies[len(seen) - 1])}}]}

    router = type("R", (), {"route_request": AsyncMock(side_effect=route)})()
    with patch("core.api_router.get_llm_router", return_value=router):
        proposal = await mutation_proposer.propose_mutation("autobot", {"success_rate": 0.3})
    assert proposal is not None
    assert proposal["proposed_changes"]["file_changes"][0]["kind"] == "patch"
    assert "def validate_data" in seen[1]
    assert '"patch"' in seen[0]
    assert router.route_request.call_args.kwargs["tier"] == "strong"


# --- judged by tests, not by wording --------------------------------------------

def propose(description, changes, **kw):
    from core.evolution import MutationType, propose_mutation
    return propose_mutation("autobot", MutationType.BEHAVIOR_CHANGE, description, "because",
                            {"file_changes": changes}, 0.1, kw.get("risk", "low"))


TOOL = {"path": "tools/zebra_counter.py", "kind": "create", "content": "def count(xs):\n    return len(xs)\n"}
TOOL_TEST = {"path": "tests/test_zebra_counter.py", "kind": "create",
             "content": "from tools.zebra_counter import count\n\n\ndef test_count():\n    assert count([1, 2]) == 2\n"}


def test_plain_wording_is_no_longer_grounds_for_rejection():
    from core.evolution import MutationStatus
    m = propose("Count zebras", [TOOL, TOOL_TEST])
    assert m.status == MutationStatus.PENDING_APPROVAL, m.rejection_reason


def test_new_code_without_a_test_is_rejected():
    from core.evolution import MutationStatus
    m = propose("Self-evolve, optimize, feedback, mutation, evolution, learn: zebra counter", [TOOL])
    assert m.status == MutationStatus.REJECTED and "test" in m.rejection_reason


def test_the_test_requirement_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("COUNCIL_REQUIRE_TESTS", "0")
    assert "test" not in (propose("Count zebras quickly", [TOOL]).rejection_reason or "")


def test_the_gate_runs_the_tests_a_proposal_brings():
    from core.evolution import get_evolution_engine
    engine, m = get_evolution_engine(), mutation([TOOL, TOOL_TEST])
    engine.mutations[m.mutation_id] = m
    done = SimpleNamespace(returncode=0, stdout="ok", stderr="")
    with patch("subprocess.run", return_value=done) as run:
        engine._run_tests_after_mutation(m.mutation_id)
    assert "tests/test_zebra_counter.py" in run.call_args.args[0]


@pytest.mark.parametrize("before,after,ok", [(0.6, 0.6, True), (0.6, 0.8, True), (0.6, 0.4, False), (None, 0.3, True)])
def test_scoreboard_gate_blocks_a_change_that_lowers_the_score(monkeypatch, before, after, ok):
    from core.evolution import get_evolution_engine
    monkeypatch.setenv("COUNCIL_SCOREBOARD_GATE", "1")
    engine = get_evolution_engine()
    with patch.object(engine, "_scoreboard_score", side_effect=[before, after]):
        result = engine._scoreboard_gate()
    assert result["passed"] is ok


def test_scoreboard_gate_is_off_by_default(monkeypatch):
    from core.evolution import get_evolution_engine
    monkeypatch.delenv("COUNCIL_SCOREBOARD_GATE", raising=False)
    engine = get_evolution_engine()
    with patch.object(engine, "_scoreboard_score") as score:
        assert engine._scoreboard_gate() == {"passed": True, "skipped": True}
    score.assert_not_called()
