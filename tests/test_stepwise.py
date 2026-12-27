"""Working one step at a time: the agent sees each result before choosing the next step."""
import json
import re
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def reply(text):
    return {"choices": [{"message": {"content": text}}]}


def act(**action):
    return reply(f"<think>next</think><action>{json.dumps(action)}</action>")


def planner_with(decide, tmp_path, monkeypatch):
    """A planner whose model is the function decide(prompt_text), working inside tmp_path."""
    from core import planning
    # Patch the editor module the planner really calls (the smoke test re-imports modules)
    monkeypatch.setitem(planning.execute_editor_action.__globals__, "PROJECT_ROOT", tmp_path)
    planner = planning.AgentPlanner("beta_worker")

    async def route(messages, **kwargs):
        return decide(messages[-1]["content"])

    planner.llm_router = type("R", (), {"route_request": AsyncMock(side_effect=route)})()
    return planner


def steps_taken(prompt):
    return prompt.split("Steps so far:")[1]


async def test_agent_uses_what_it_reads(tmp_path, monkeypatch):
    (tmp_path / "notes.txt").write_text("Bring keys.\nThe codeword is heron-41.\n")

    def decide(prompt):
        done = steps_taken(prompt)
        if "READ notes.txt" not in done:
            return act(tool="editor", input="READ notes.txt", why="find the codeword")
        if "CREATE answer.txt" not in done:
            word = re.search(r"codeword is ([\w-]+)", done).group(1)
            return act(tool="editor", input=f"CREATE answer.txt\n{word}", why="write it")
        return act(tool="finish", summary="wrote the codeword")

    result = await planner_with(decide, tmp_path, monkeypatch).run_goal("Copy the codeword", run_gate=False)
    assert (tmp_path / "answer.txt").read_text().strip() == "heron-41"
    assert result["status"] == "completed" and result["summary"] == "wrote the codeword"
    assert result["files_modified"] == ["answer.txt"]


async def test_agent_can_recover_from_a_failed_step(tmp_path, monkeypatch):
    (tmp_path / "motto.txt").write_text("slow and steady\n")

    def decide(prompt):
        done = steps_taken(prompt)
        if "PATCH" not in done:
            return act(tool="editor", input="PATCH motto.txt\nfast\n---\nquick", why="guess")
        if "failed" in done and "slow\n---\nquick" not in done:
            return act(tool="editor", input="PATCH motto.txt\nslow\n---\nquick", why="use the real text")
        return act(tool="finish", summary="done")

    result = await planner_with(decide, tmp_path, monkeypatch).run_goal("Fix the motto", run_gate=False)
    assert (tmp_path / "motto.txt").read_text() == "quick and steady\n"
    assert [r["status"] for r in result["results"]] == ["failed", "completed"]
    assert result["status"] == "completed"


async def test_run_stops_at_the_step_limit(tmp_path, monkeypatch):
    planner = planner_with(lambda p: act(tool="editor", input="LIST .", why="look"), tmp_path, monkeypatch)
    result = await planner.run_goal("Never finishes", max_steps=4, run_gate=False)
    assert result["status"] == "failed" and result["failed_reason"] == "step limit reached"
    assert len(result["results"]) == 4


async def test_unusable_replies_end_the_run(tmp_path, monkeypatch):
    planner = planner_with(lambda p: reply("I think we should consider our options"), tmp_path, monkeypatch)
    result = await planner.run_goal("Anything", run_gate=False)
    assert result["status"] == "failed" and "could not be used" in result["failed_reason"]
    assert planner.llm_router.route_request.call_count == 3


async def test_a_failing_test_gate_reverts_the_files(tmp_path, monkeypatch):
    def decide(prompt):
        if "CREATE new.txt" not in steps_taken(prompt):
            return act(tool="editor", input="CREATE new.txt\nx", why="write")
        return act(tool="finish", summary="done")

    planner = planner_with(decide, tmp_path, monkeypatch)
    with patch.object(planner, "_run_post_goal_tests", return_value={"passed": False}), \
         patch.object(planner, "_rollback_files", return_value={"reverted": ["new.txt"]}) as rollback:
        result = await planner.run_goal("Write a file")
    rollback.assert_called_once_with(["new.txt"])
    assert result["status"] == "failed" and result["failed_reason"] == "post_goal_tests_failed"


async def test_each_decision_goes_to_the_strong_model(tmp_path, monkeypatch):
    planner = planner_with(lambda p: act(tool="finish", summary="nothing to do"), tmp_path, monkeypatch)
    await planner.run_goal("Anything", run_gate=False)
    assert planner.llm_router.route_request.call_args.kwargs["tier"] == "strong"


def loop_with_goal():
    from core.agent_loop import get_agent_loop
    loop = get_agent_loop("alpha_evaluator", 1)
    loop.goal_store = MagicMock()
    loop.goal_store.get_pending_goals.return_value = [
        {"goal_id": "g-9", "description": "Do the thing", "metadata": {}}]
    loop.planner = MagicMock()
    loop.planner.run_goal = AsyncMock(return_value={"status": "completed", "results": []})
    loop.planner.create_plan = AsyncMock(return_value={"status": "failed", "error": "x"})
    loop.planner.verify_goal = AsyncMock(return_value={"verified": True, "confidence": 0.9, "reason": "r"})
    return loop


async def run_one_goal(loop):
    with patch("core.agent_loop.send_council_message", AsyncMock()), patch("core.agent_loop.log_trajectory"):
        await loop._select_and_execute_goal("c1", datetime.utcnow())


async def test_goals_run_step_by_step_by_default(monkeypatch):
    monkeypatch.delenv("COUNCIL_PLAN_MODE", raising=False)
    loop = loop_with_goal()
    await run_one_goal(loop)
    loop.planner.run_goal.assert_awaited_once_with("Do the thing")
    loop.planner.create_plan.assert_not_called()
    assert loop.goal_store.update_goal_status.call_args_list[-1].args[1] == "completed"


async def test_upfront_planning_is_still_available(monkeypatch):
    monkeypatch.setenv("COUNCIL_PLAN_MODE", "upfront")
    loop = loop_with_goal()
    await run_one_goal(loop)
    loop.planner.create_plan.assert_awaited_once()
    loop.planner.run_goal.assert_not_called()


async def test_scoreboard_can_score_the_step_by_step_mode(tmp_path):
    from scoreboard.run import run_scoreboard
    from scoreboard.tasks import TASKS

    def decide(prompt):
        if "Steps so far:" not in prompt:
            return reply('{"verified": true, "confidence": 0.9, "reason": "ok"}')
        done = steps_taken(prompt)
        folder = re.search(r"The file (\S+)/notes\.txt", prompt).group(1)
        if "READ" not in done:
            return act(tool="editor", input=f"READ {folder}/notes.txt", why="look")
        if "CREATE" not in done:
            word = re.search(r"codeword is ([\w-]+)", done).group(1)
            return act(tool="editor", input=f"CREATE {folder}/answer.txt\n{word}", why="write")
        return act(tool="finish", summary="done")

    async def route(messages, **kwargs):
        return decide(messages[-1]["content"])

    router = type("R", (), {"route_request": AsyncMock(side_effect=route)})()
    tasks = [t for t in TASKS if t.id == "find_codeword"]
    with patch("core.planning.get_llm_router", return_value=router):
        report = await run_scoreboard(tasks=tasks, results_dir=tmp_path, mode="stepwise")
    assert report["mode"] == "stepwise" and report["score"] == 1.0
