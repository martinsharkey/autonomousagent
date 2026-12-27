"""Strong models plan and edit; fast models do the routine calls."""
from unittest.mock import AsyncMock

import pytest
import yaml


@pytest.fixture
def pool(tmp_path, monkeypatch):
    config = {
        "providers": [
            {"name": "big", "api_key_env": "BIG_KEY", "base_url": "https://big.invalid/v1",
             "default_model": "big-1", "weight": 1, "path": "chat/completions", "tier": "strong"},
            {"name": "quick", "api_key_env": "QUICK_KEY", "base_url": "https://quick.invalid/v1",
             "default_model": "quick-1", "weight": 9, "path": "chat/completions", "tier": "fast"},
        ],
        "router": {"max_retries": 2},
    }
    path = tmp_path / "providers.yaml"
    path.write_text(yaml.safe_dump(config))
    monkeypatch.setenv("BIG_KEY", "k1")
    monkeypatch.setenv("QUICK_KEY", "k2")
    from core.api_router import LLMProviderPool
    return LLMProviderPool(config_path=str(path))


def picks(pool, tier, n=20):
    return {pool._select_provider(tier)["name"] for _ in range(n)}


def test_each_tier_gets_its_own_model(pool):
    assert picks(pool, "strong") == {"big"}
    assert picks(pool, "fast") == {"quick"}


def test_a_tier_with_nothing_available_falls_back_to_any_model(pool):
    pool._set_cooldown("big", 600)
    assert picks(pool, "strong") == {"quick"}


async def test_requests_default_to_the_fast_tier(pool):
    seen = []

    async def call(provider, *args):
        seen.append(provider["name"])
        return {"choices": [{"message": {"content": "ok"}}]}

    pool._call_provider = call
    pool._needs_auto_benchmark = lambda: False
    await pool.route_request([{"role": "user", "content": "hi"}])
    await pool.route_request([{"role": "user", "content": "hi"}], tier="strong")
    assert seen == ["quick", "big"]


async def test_planning_asks_for_the_strong_tier():
    from core.planning import AgentPlanner
    planner = AgentPlanner("autobot")
    planner.llm_router = type("R", (), {"route_request": AsyncMock(
        return_value={"choices": [{"message": {"content": '<action>{"steps": []}</action>'}}]})})()
    await planner.create_plan("anything")
    assert planner.llm_router.route_request.call_args.kwargs["tier"] == "strong"


def test_shipped_config_lists_the_two_models():
    providers = {p["name"]: p for p in yaml.safe_load(open("providers.yaml"))["providers"]}
    assert providers["zai"]["default_model"] == "glm-5.3" and providers["zai"]["tier"] == "strong"
    assert providers["openai"]["default_model"] == "gpt-6-luna" and providers["openai"]["tier"] == "fast"
