"""pytest configuration and fixtures."""

import pytest
from unittest.mock import MagicMock, patch


@pytest.fixture
def mock_ollama():
    """Mock ChatOllama for tests."""
    with patch('core.ollama_client.ChatOllama') as mock_class:
        # Create a mock instance
        mock_instance = MagicMock()
        
        # When invoke() is called, return a mock response
        mock_response = MagicMock()
        mock_response.content = "test response from mocked model"
        mock_instance.invoke.return_value = mock_response
        
        # When the class is instantiated, return the mock instance
        mock_class.return_value = mock_instance
        
        yield mock_instance


@pytest.fixture
def mock_goals_store():
    """Mock goal store for tests."""
    mock_store = MagicMock()
    mock_store.create_goal.return_value = "goal_123"
    mock_store.get_status.return_value = {"status": "pending"}
    yield mock_store


@pytest.fixture
def mock_ollama_for_all_agents():
    """Patch ChatOllama for all agent imports."""
    with patch('core.ollama_client.ChatOllama') as mock_class:
        mock_instance = MagicMock()
        mock_response = MagicMock()
        mock_response.content = "mocked agent response"
        mock_instance.invoke.return_value = mock_response
        mock_class.return_value = mock_instance
        yield mock_instance


# Signing needs a key; tests use a throwaway one when none is set.
import os
os.environ.setdefault("HMAC_SECRET_KEY", "test-only-key-not-for-production-use-0123456789")


@pytest.fixture(autouse=True)
def fresh_mutation_memory(tmp_path, monkeypatch):
    """Give each test its own mutation history, so runs do not affect each other."""
    from core import evolution, mutation_deduplicator as dedup
    monkeypatch.setattr(evolution, "EVOLUTION_DIR", str(tmp_path / "evolution"))
    monkeypatch.setattr(evolution, "_evolution_engine", None, raising=False)
    monkeypatch.setattr(dedup, "DEDUP_CACHE_FILE", str(tmp_path / "dedup_cache.json"))
    monkeypatch.setattr(dedup, "DEFERRED_CACHE_FILE", str(tmp_path / "deferred.json"))
    monkeypatch.setattr(
        dedup, "_deduplicator",
        dedup.MutationDeduplicator(history_dir=str(tmp_path / "evolution" / "mutations")))


@pytest.fixture(autouse=True)
def changes_not_paused(monkeypatch):
    """Tests never touch the real repository, even when the gate runs them with
    git writes switched on, and a stop issued in one test must not leak into the next."""
    monkeypatch.delenv("COUNCIL_ALLOW_GIT_WRITES", raising=False)
    monkeypatch.delenv("COUNCIL_PUSH_TO_MAIN", raising=False)
    yield
    try:
        from core.git_guard import resume_changes
        resume_changes()
    except ImportError:
        pass


@pytest.fixture(autouse=True)
def provider_settings_in_tmp(tmp_path, monkeypatch):
    """Benchmark results written during tests stay out of the repository."""
    from core import provider_benchmark
    monkeypatch.setattr(provider_benchmark, "SETTINGS_FILE", tmp_path / "provider_settings.json")
