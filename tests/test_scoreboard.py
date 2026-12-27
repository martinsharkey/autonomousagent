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
        report = await run_scoreboard(tasks=tasks, results_dir=tmp_path, mode="upfront")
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
        report = await run_scoreboard(tasks=tasks, results_dir=tmp_path, mode="upfront")
    assert report["score"] == 0.0
    assert "no providers" in report["results"][0]["error"]


async def test_scoreboard_skips_the_repository_test_gate(tmp_path):
    tasks = [t for t in TASKS if t.id == "create_file"]
    with patch("core.planning.get_llm_router", return_value=scripted_model(hello_plan)), \
         patch("core.planning.AgentPlanner._run_post_goal_tests") as gate:
        await run_scoreboard(tasks=tasks, results_dir=tmp_path, mode="upfront")
    gate.assert_not_called()


# --- every task can be solved through the real tool interface -----------------

def _act(**action):
    return reply(f"<think>next</think><action>{json.dumps(action)}</action>")


def _edit(text):
    return {"tool": "editor", "input": text, "why": "step"}


def _solutions(w):
    """For each task, the steps a capable model would take. Later steps use what was read."""
    import re

    def total(seen):
        return str(sum(int(n) for n in re.findall(r",(\d+)", seen)))

    def whisper(seen):
        return re.search(r"def whisper.*?lower\(\)", seen, re.S).group()

    def codeword(seen):
        return re.search(r"codeword is ([\w-]+)", seen).group(1)

    def wrong_sum(seen):
        return re.search(r"total = (a . b)", seen).group(1)

    def retries(seen):
        config = json.loads(re.search(r'\{"retries".*?\}', seen).group())
        config["retries"] = 5
        return json.dumps(config)

    return {
        "create_file": [lambda seen: _edit(f"CREATE {w}/hello.txt\nhello")],
        "write_module": [lambda seen: _edit(
            f"CREATE {w}/greet.py\ndef greet(name):\n    return f'Hello, {{name}}!'\n")],
        "write_json": [lambda seen: _edit(f'CREATE {w}/settings.json\n{{"name": "council", "agents": 3}}')],
        "two_files": [lambda seen: _edit(f"CREATE {w}/a.txt\n1"), lambda seen: _edit(f"CREATE {w}/b.txt\n2")],
        "patch_text": [lambda seen: _edit(f"PATCH {w}/motto.txt\nslow\n---\nquick")],
        "fix_bug": [
            lambda seen: _edit(f"READ {w}/calc.py"),
            lambda seen: _edit(f"PATCH {w}/calc.py\n{wrong_sum(seen)}\n---\na + b"),
        ],
        "add_function": [
            lambda seen: _edit(f"READ {w}/textutils.py"),
            lambda seen: _edit(
                f"WRITE {w}/textutils.py\n{whisper(seen)}\n\n\n"
                "def shout(text):\n    return text.upper() + '!'\n"),
        ],
        "update_json": [
            lambda seen: _edit(f"READ {w}/config.json"),
            lambda seen: _edit(f"WRITE {w}/config.json\n{retries(seen)}"),
        ],
        "find_codeword": [
            lambda seen: _edit(f"READ {w}/notes.txt"),
            lambda seen: _edit(f"CREATE {w}/answer.txt\n{codeword(seen)}"),
        ],
        "sum_column": [
            lambda seen: _edit(f"READ {w}/sales.csv"),
            lambda seen: _edit(f"CREATE {w}/total.txt\n{total(seen)}"),
        ],
    }


async def test_every_task_is_solvable_step_by_step_through_the_editor(tmp_path):
    import re

    async def route(messages, **kwargs):
        prompt = messages[-1]["content"]
        if "Steps so far:" not in prompt:
            return reply('{"verified": true, "confidence": 0.9, "reason": "ok"}')
        folder = re.search(r"scoreboard/workspace/\w+", prompt).group()
        seen = prompt.split("Steps so far:")[1].split("Reply exactly as:")[0]
        steps = _solutions(folder)[folder.rsplit("/", 1)[1]]
        taken = len(re.findall(r"^\d+\. editor:", seen, re.M))
        if taken < len(steps):
            return _act(**steps[taken](seen))
        return _act(tool="finish", summary="done")

    router = type("Router", (), {"route_request": AsyncMock(side_effect=route)})()
    with patch("core.planning.get_llm_router", return_value=router):
        report = await run_scoreboard(results_dir=tmp_path, mode="stepwise")
    failed = [(r["id"], r["detail"], r["error"]) for r in report["results"] if not r["passed"]]
    assert not failed, failed
    assert report["score"] == 1.0 and report["false_claims"] == 0
