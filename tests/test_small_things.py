"""Status shows the self-change controls, and the proposer can read several files."""
import json
from unittest.mock import AsyncMock, patch

import pytest


@pytest.mark.parametrize("writes,main,paused,expected", [
    (None, None, False, "off"),
    ("1", None, False, "pull requests"),
    ("1", "1", False, "straight to main"),
    ("1", "1", True, "paused"),
    (None, None, True, "paused"),
])
def test_status_line_describes_the_self_change_controls(monkeypatch, writes, main, paused, expected):
    from core import git_guard
    for name, value in (("COUNCIL_ALLOW_GIT_WRITES", writes), ("COUNCIL_PUSH_TO_MAIN", main)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    if paused:
        git_guard.pause_changes()
    assert expected in git_guard.describe_change_controls()


async def test_status_reply_includes_the_controls(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from council_daemon import CouncilDaemon
    from core.git_guard import pause_changes
    pause_changes()
    daemon = SimpleNamespace(
        goal_store=MagicMock(get_status_summary=MagicMock(return_value="Goals: none")),
        autonomy_controller=MagicMock(get_status=MagicMock(return_value={"level": "limited"})),
    )
    text = await CouncilDaemon._get_status_handler(daemon)
    assert "Self-change: paused" in text


async def ask_proposer(first_reply):
    from core import mutation_proposer
    second = {
        "mutation_type": "tool_addition", "description": "Tidy", "rationale": "clearer",
        "risk_level": "low", "expected_improvement": 0.1,
        "proposed_changes": {"file_changes": [{
            "path": "tools/validate_data.py", "kind": "patch",
            "search": "Validate if DataFrame contains all required columns.",
            "replace": "Check that the DataFrame has every required column."}]},
    }
    replies, seen = [first_reply, second], []

    async def route(messages, **kwargs):
        seen.append(messages[-1]["content"])
        return {"choices": [{"message": {"content": json.dumps(replies[min(len(seen), 2) - 1])}}]}

    router = type("R", (), {"route_request": AsyncMock(side_effect=route)})()
    with patch("core.api_router.get_llm_router", return_value=router):
        proposal = await mutation_proposer.propose_mutation("autobot", {"success_rate": 0.3})
    return proposal, seen


async def test_proposer_can_read_several_files_at_once():
    proposal, seen = await ask_proposer({"read_first": ["tools/validate_data.py", "tools/web_scraper.py"]})
    assert proposal is not None
    assert "def validate_data" in seen[1] and "class WebScraper" in seen[1]
    assert 'path="tools/validate_data.py"' in seen[1]


async def test_proposer_reads_at_most_three_files_and_skips_ones_it_may_not_see():
    wanted = [".env", "tools/validate_data.py", "tools/web_scraper.py", "tools/monitor.py", "tools/repo_janitor.py"]
    _, seen = await ask_proposer({"read_first": wanted})
    assert seen[1].count("<file path=") == 3
    assert ".env" not in seen[1].split("You asked to read")[1].split("<file")[0]
    assert "repo_janitor.py" not in seen[1].split("You asked to read")[1]
