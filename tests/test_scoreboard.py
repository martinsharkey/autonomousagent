"""The scoreboard gives an honest number: its checks can pass, can fail, and ignore the model's own claims."""
import json
from unittest.mock import AsyncMock, patch

import pytest

from scoreboard.run import run_scoreboard
from scoreboard.tasks import TASKS


@pytest.mark.parametrize("task", TASKS, ids=[t.id for t in TASKS])
def test_check_fails_untouched_and_passes_on_the_reference_answer(task, tmp_path):
    task.setup(tmp_path)
    assert task.check(tmp_path)[0] is False
    task.solve(tmp_path)
    passed, detail = task.check(tmp_path)
    assert passed, detail


def test_there_are_tasks_of_both_kinds():
    kinds = {t.kind for t in TASKS}
    assert kinds == {"blind", "needs_reading"}
    assert len({t.id for t in TASKS}) == len(TASKS) >= 10


def reply(text):
    return {"choices": [{"message": {"content": text}}]}


def scripted_model(plan_for):
    """A stand-in model: plans what plan_for returns and always claims success."""

    async def route(messages, **kwargs):
        text = messages[-1]["content"]
        if "Available tools:" in text:
            return reply(f"<action>{json.dumps({'steps': plan_for(text)})}</action>")
        return reply('{"verified": true, "confidence": 0.9, "reason": "looks done"}')

    return type("Router", (), {"route_request": AsyncMock(side_effect=route)})()


def hello_plan(text):
    if "hello.txt" not in text:
        return []
    path = text.split("Create the file ")[1].split(" ")[0]
    return [{"step": 1, "action": "write it", "tool": "editor", "input": f"CREATE {path}\nhello"}]


async def test_scoreboard_scores_by_the_check_not_by_the_models_claim(tmp_path):
    tasks = [t for t in TASKS if t.id in ("create_file", "write_json")]
    with patch("core.planning.get_llm_router", return_value=scripted_model(hello_plan)):
        report = await run_scoreboard(tasks=tasks, results_dir=tmp_path)
    by_id = {r["id"]: r for r in report["results"]}
    assert by_id["create_file"]["passed"] is True
    assert by_id["write_json"]["passed"] is False
    assert by_id["write_json"]["model_claimed_success"] is True
    assert report["score"] == 0.5
    assert report["false_claims"] == 1
    saved = json.loads((tmp_path / "latest.json").read_text())
    assert saved["score"] == 0.5


async def test_scoreboard_survives_a_model_that_errors(tmp_path):
    tasks = [t for t in TASKS if t.id == "create_file"]
    router = type("Router", (), {"route_request": AsyncMock(side_effect=RuntimeError("no providers"))})()
    with patch("core.planning.get_llm_router", return_value=router):
        report = await run_scoreboard(tasks=tasks, results_dir=tmp_path)
    assert report["score"] == 0.0
    assert "no providers" in report["results"][0]["error"]


async def test_scoreboard_skips_the_repository_test_gate(tmp_path):
    tasks = [t for t in TASKS if t.id == "create_file"]
    with patch("core.planning.get_llm_router", return_value=scripted_model(hello_plan)), \
         patch("core.planning.AgentPlanner._run_post_goal_tests") as gate:
        await run_scoreboard(tasks=tasks, results_dir=tmp_path)
    gate.assert_not_called()
