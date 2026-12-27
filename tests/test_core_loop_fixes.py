"""Regression tests for the faults that stopped the council working."""
import asyncio
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent


def reply(text):
    return {"choices": [{"message": {"content": text}}]}


def test_checkpointer_supports_async_and_sync(tmp_path):
    from typing import TypedDict
    from langgraph.graph import StateGraph, START, END
    from core.checkpointer import make_checkpointer

    class S(TypedDict):
        n: int

    g = StateGraph(S)
    g.add_node("inc", lambda s: {"n": s["n"] + 1})
    g.add_edge(START, "inc")
    g.add_edge("inc", END)
    app = g.compile(checkpointer=make_checkpointer(tmp_path / "c.db"))
    cfg = {"configurable": {"thread_id": "t"}}

    async def run():
        return [c async for c in app.astream({"n": 0}, config=cfg)]

    assert asyncio.run(run()) == [{"inc": {"n": 1}}]
    assert app.invoke({"n": 5}, config=cfg)["n"] == 6


@pytest.mark.parametrize("response", [
    RuntimeError("no providers"),
    reply("not json at all"),
    reply('<action>{"reasoning": "no vote key"}</action>'),
])
async def test_unusable_vote_counts_as_reject(response, tmp_path, monkeypatch):
    from core.evolution import get_evolution_engine, MutationStatus, MutationType
    engine = get_evolution_engine()
    m = engine.propose_mutation(
        "autobot", MutationType.PARAMETER_ADJUSTMENT, f"vote test {tmp_path.name}",
        f"rationale {tmp_path.name}", {"file_changes": [{"path": f"tools/{tmp_path.name}.py", "kind": "create", "content": "X = 1\n"}]},
        0.1, "medium")
    engine.request_approval(m.mutation_id)
    kw = {"side_effect": response} if isinstance(response, Exception) else {"return_value": response}
    router = type("R", (), {"route_request": AsyncMock(**kw)})()
    with patch("core.api_router.get_llm_router", return_value=router):
        result = await engine.collect_council_votes(m.mutation_id)
    assert {v["vote"] for v in result["votes"].values()} == {"reject"}
    assert engine.get_mutation(m.mutation_id).status != MutationStatus.APPROVED


def planner():
    from core.planning import AgentPlanner
    return AgentPlanner("autobot")


async def test_editor_step_runs_its_input_not_its_description():
    step = {"step": 1, "action": "Look at the dependencies", "tool": "editor",
            "input": "READ requirements.txt"}
    result = await planner().execute_step(step, {})
    assert result["status"] == "completed", result


async def test_shell_step_runs_its_input():
    with patch("core.planning.execute_in_sandbox", return_value="ok") as run:
        await planner().execute_step(
            {"step": 1, "action": "List files", "tool": "shell_exec", "input": "ls"}, {})
    run.assert_called_once_with("ls")


@pytest.mark.parametrize("output", [
    "ERROR: Docker required for sandbox execution.",
    "Command failed with exit code 2:\nboom",
    "Command timed out after 30 seconds",
    "Sandbox execution error: boom",
])
async def test_shell_error_marks_step_failed(output):
    with patch("core.planning.execute_in_sandbox", return_value=output):
        result = await planner().execute_step(
            {"step": 1, "action": "x", "tool": "shell_exec", "input": "ls"}, {})
    assert result["status"] == "failed"


async def test_plan_prompt_tells_model_the_input_format():
    p = planner()
    p.llm_router = type("R", (), {"route_request": AsyncMock(
        return_value=reply('<action>{"steps": []}</action>'))})()
    await p.create_plan("anything")
    prompt = p.llm_router.route_request.call_args.kwargs["messages"][1]["content"]
    for needed in ('"input"', "READ <path>", "PATCH <path>"):
        assert needed in prompt


def test_test_plugin_is_a_declared_dependency():
    assert "pytest-timeout" in (ROOT / "requirements.txt").read_text()


def test_compensate_leaves_uncommitted_work_alone(monkeypatch):
    from core import rollback
    monkeypatch.delenv("COUNCIL_ALLOW_GIT_WRITES", raising=False)
    with patch.object(rollback.subprocess, "run") as run, \
         patch.object(rollback, "log_event"):
        out = rollback.compensate_node({"loop_count": 5, "last_snapshot": __file__})
    run.assert_not_called()
    assert out["requires_operator_approval"] is True


def test_git_writes_are_off_unless_opted_in(monkeypatch):
    from core.git_guard import git_writes_allowed
    monkeypatch.delenv("COUNCIL_ALLOW_GIT_WRITES", raising=False)
    assert not git_writes_allowed()
    monkeypatch.setenv("COUNCIL_ALLOW_GIT_WRITES", "1")
    assert git_writes_allowed()


async def explore(agent_reply, verified):
    """Run one exploration through the real graph with a scripted model."""
    from core.agent_loop import get_agent_loop
    from core.planning import AgentPlanner
    model = AsyncMock(return_value=reply(agent_reply))
    verify = AsyncMock(return_value={"verified": verified, "confidence": 0.9, "reason": "r"})
    loop = get_agent_loop("autobot", 1)
    with patch("agents.autobot.llm_router.route_request", model), \
         patch.object(AgentPlanner, "verify_goal", verify), \
         patch.object(type(loop), "_has_unresolved_blockers", return_value=False), \
         patch("core.agent_loop.send_council_message", AsyncMock()):
        await loop._explore("test")
    return loop.last_execution, model, verify


async def test_verified_exploration_succeeds():
    result, _, verify = await explore("Findings. CONSENSUS_REACHED", True)
    assert result["status"] == "completed", result
    assert "Findings." in str(verify.call_args)


async def test_unverified_exploration_fails():
    result, _, _ = await explore("Done. CONSENSUS_REACHED", False)
    assert result["status"] == "failed"


async def test_exploration_that_never_finishes_fails_unverified():
    result, _, verify = await explore("still thinking", True)
    assert result["status"] == "failed"
    verify.assert_not_called()


async def test_agent_is_told_how_to_finish():
    _, model, _ = await explore("CONSENSUS_REACHED", True)
    system = str(model.call_args.kwargs["messages"][0])
    for keyword in ("CONSENSUS_REACHED", "EXECUTE_CODE", "REVIEW_REQUIRED"):
        assert keyword in system
