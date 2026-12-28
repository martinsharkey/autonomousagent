"""Propose mutations from performance + trajectory data."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

VALID_PARAMS = {
    "autobot": [
        "max_retries",
        "system_prompt",
        "strategy",
        "learning_rate",
        "response_style",
        "evaluation_criteria",
        "context_window",
    ],
    "alpha_evaluator": [
        "system_prompt",
        "strategy",
        "evaluation_criteria",
        "scoring_weights",
        "threshold",
    ],
    "beta_worker": [
        "max_retries",
        "system_prompt",
        "strategy",
        "learning_rate",
        "execution_mode",
        "task_priority",
    ],
}

RECENT_PROPOSALS_MAX = 8

FILE_MUTATION_ALLOWLIST = [
    "agents/",
    "core/",
    "governance/",
    "tools/",
    "microbots/",
    "tests/",
    "providers.yaml",
    "README.md",
    "MISSION_PURPOSE.md",
    "MUTATIONS_ROADMAP.md",
    "TODO.md",
    "session_log.md",
]

FILE_MUTATION_DENYLIST = [
    ".env",
    ".git",
    "secrets/",
    "autonomous_loops/",
]

PILLAR_GUIDANCE = {
    1: "Propose improvements to error handling, failure recovery, learning mechanisms, feedback loops",
    2: "Propose quota optimization, provider switching, request caching, batch processing",
    3: "Propose new provider support, improved failover, multi-provider testing",
    4: "Propose state management improvements, checkpoint verification, recovery procedures",
    5: "Propose Telegram improvements, natural language support, status reporting",
}

MISSION_PILLARS = {
    1: "Recursive Self-Evolution",
    2: "Autonomous Resource Optimization",
    3: "Model Agnosticism",
    4: "Durable Local State",
    5: "Companion Alignment",
}

CURRENT_PILLAR_FILE = "evolution/current_pillar.txt"


def _load_current_pillar() -> int:
    try:
        with open(CURRENT_PILLAR_FILE, "r") as f:
            val = f.read().strip()
            return int(val)
    except Exception:
        return 1


def _save_current_pillar(pillar: int) -> None:
    try:
        from pathlib import Path

        Path("evolution").mkdir(parents=True, exist_ok=True)
        with open(CURRENT_PILLAR_FILE, "w") as f:
            f.write(str(((pillar % 5) + 5) % 5 or 5))
    except Exception:
        pass


def _readable_file(path: str) -> Optional[str]:
    """Content of a file the proposer may read and change, or None."""
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    if path.startswith("/") or ".." in path.split("/"):
        return None
    if any(path.startswith(d) for d in FILE_MUTATION_DENYLIST):
        return None
    if not any(path.startswith(a) or path == a for a in FILE_MUTATION_ALLOWLIST):
        return None
    target = root / path
    if not target.is_file() or target.stat().st_size > 60_000:
        return None
    try:
        return target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


MAX_FILES_TO_READ = 3
MAX_CHARS_TO_READ = 60_000


def _readable_files(paths: List[Any]) -> Dict[str, str]:
    """The first few requested files the proposer may see, within a total size budget."""
    shown: Dict[str, str] = {}
    budget = MAX_CHARS_TO_READ
    for path in paths:
        if len(shown) == MAX_FILES_TO_READ:
            break
        text = _readable_file(path) if isinstance(path, str) else None
        if text is None or len(text) > budget or path in shown:
            continue
        shown[path] = text
        budget -= len(text)
    return shown


async def select_mission_pillar() -> int:
    current = _load_current_pillar()
    next_pillar = (current % 5) + 1
    _save_current_pillar(next_pillar)
    return next_pillar


PROMPT_TEMPLATE = """\
You are the Mutation Proposer for agent `{agent_name}`.

MISSION PILLARS:
- Pillar 1: Recursive Self-Evolution - improve ability to learn and adapt
- Pillar 2: Autonomous Resource Optimization - reduce costs and optimize free tier usage
- Pillar 3: Model Agnosticism - support multiple LLM providers
- Pillar 4: Durable Local State - improve persistence and recovery
- Pillar 5: Companion Alignment - improve human-council communication

CURRENT FOCUS PILLAR: Pillar {current_mission_pillar} - {pillar_name}

Your job: Propose mutations that ADVANCE Pillar {current_mission_pillar}

For Pillar {current_mission_pillar}, consider:
{pillar_guidance}

Recent performance:
{performance_text}

Recent trajectories (recent tool invocations):
{trajectory_text}

Recent proposals (avoid repeating these):
{recent_proposals_text}

Council discussion context:
{council_discussion}

Learning from past mutations:
{learned_context}

Existing architecture (do NOT duplicate these):
{existing_architecture}

Return JSON only:
{{
  "mutation_type": "parameter_adjustment" | "prompt_optimization" | "strategy_evolution" | "tool_addition",
  "description": "short description of the proposed change",
  "rationale": "why this change is expected to help",
  "proposed_changes": {{"file_changes": [{{"path": "tools/new_tool.py", "kind": "create", "content": "..."}}]}},
  "risk_level": "low" | "medium" | "high",
  "expected_improvement": 0.1
}}

Rules:
- STRONGLY PREFER real code or tool mutations over parameter tweaks.
- Valid file paths: agents/*.py, tools/*.py, governance/*.py, microbots/*.py, tests/*.py, providers.yaml, README.md, MISSION_PURPOSE.md, MUTATIONS_ROADMAP.md, TODO.md, session_log.md, core/*.py (except forbidden files).
- FORBIDDEN: core/agent_loop.py, core/api_router.py, core/evolution.py, core/telegram.py, council_daemon.py, core/state.py, core/graph.py, core/rollback.py, core/snapshots.py, core/checkpointer.py, core/planning.py, core/curiosity.py, core/communication.py, .env, .git, secrets/, autonomous_loops/.
- File changes format: {{"file_changes": [{{"path": "tools/new_tool.py", "kind": "create", "content": "..."}}]}}.
- To change an existing file, use a patch instead of resending the file: {{"path": "tools/x.py", "kind": "patch", "search": "text copied exactly from the file", "replace": "new text"}}. The search text must appear exactly once in the file.
- If you need to see a file before changing it, return only {{"read_first": ["path/a.py", "path/b.py"]}} (up to three files) and you will be shown their content.
- A new Python file must come with a test: add tests/test_<name>.py to the same file_changes.
- You may include `commit_message`.
- Valid config params for this agent: {valid_params}. Put them directly inside `proposed_changes` without a `params` wrapper.
- Do NOT propose temperature changes.
- `expected_improvement` is 0.0-1.0.
- If no good proposal exists, return {{"proposed_changes": {{}}}}.
"""


def _format_performance(performance: Dict[str, Any]) -> str:
    lines = []
    for key in ["success_rate", "avg_latency", "error_rate", "score", "evaluation_score"]:
        if key in performance:
            lines.append(f"- {key}: {performance[key]}")
    return "\n".join(lines) if lines else "- no explicit metrics provided"


def _format_trajectories(trajectories: Optional[List[str]]) -> str:
    if not trajectories:
        return "- no recent trajectories provided"
    lines = []
    for item in trajectories[-8:]:
        lines.append(f"- {item}")
    return "\n".join(lines)


def _format_recent_proposals(recent_proposals: Optional[List[Dict[str, Any]]]) -> str:
    if not recent_proposals:
        return "- no recent proposals"
    lines = []
    for item in recent_proposals[-RECENT_PROPOSALS_MAX:]:
        desc = item.get("description", "")
        changes = item.get("proposed_changes", {})
        lines.append(f"- {desc} | {json.dumps(changes)[:120]}")
    return "\n".join(lines)


def _load_existing_architecture() -> str:
    """Return a concise inventory of existing core modules/components."""
    modules = [
        "core/telegram.py - Telegram bot + command listener",
        "core/evolution.py - Mutation engine with council votes",
        "core/agent_loop.py - Autonomous agent loop",
        "core/curiosity.py - Curiosity scoring",
        "core/feedback.py - Feedback loop",
        "core/learning.py - Pattern extraction and recommendations",
        "core/goals.py - Goal store (SQLite)",
        "core/agent_config.py - Versioned agent config store",
        "core/health.py - Health checks",
        "core/api_router.py - LLM provider router",
        "core/planning.py - Agent planner with tool use",
        "core/sandbox.py - Sandbox execution",
        "core/model_check.py - Model preflight checks",
        "core/checkpointer.py - Durable state checkpointer",
        "tools/mcp_registry.py - Tool registry",
        "tools/code_validator.py - AST-based static analyzer",
        "tools/provider_optimizer.py - Provider fallback/caching",
        "governance/audit_log.py - HMAC audit log",
        "governance/consensus.py - Council consensus engine",
        "governance/zero_trust.py - Zero-trust messaging",
        "governance/keys.py - Key management + rotation",
        "governance/rotate_keys.py - Key rotation CLI",
    ]
    return "Existing architecture (do NOT duplicate these):\n" + "\n".join(
        f"- {m}" for m in modules
    )


def _build_learning_context(agent_name: str) -> str:
    try:
        from core.evolution import get_evolution_engine

        engine = get_evolution_engine()
        promoted = engine.get_promoted_mutations(agent_name, limit=3)
        failed = engine.get_failed_mutations(agent_name, limit=3)

        context = "## What Worked (Promoted Mutations):\n"
        if promoted:
            for m in promoted:
                improvement = (
                    m.implementation_result.get("improvement")
                    if isinstance(m.implementation_result, dict)
                    else None
                )
                context += f"✅ {m.description}"
                if improvement:
                    context += f" — improvement: {improvement}"
                context += "\n"
        else:
            context += "- no promoted mutations yet\n"

        context += "\n## What Failed (Rolled Back / Failed):\n"
        if failed:
            for m in failed:
                reason = (
                    m.implementation_result.get("reason_rollback")
                    if isinstance(m.implementation_result, dict)
                    else str(m.implementation_result)
                )
                context += f"❌ {m.description}: {reason}\n"
        else:
            context += "- no failed mutations yet\n"

        return context
    except Exception:
        return "- unable to load learning context"


async def propose_mutation(
    agent_name: str,
    performance: Dict[str, Any],
    recent_trajectories: Optional[List[str]] = None,
    recent_proposals: Optional[List[Dict[str, Any]]] = None,
    mission_pillar: Optional[int] = None,
    council_discussion: Optional[str] = None,
    learned_context: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Generate a mutation proposal from current performance state.

    Args:
        agent_name: Agent proposing.
        performance: Current metrics.
        recent_trajectories: Recent tool invocations.
        recent_proposals: Recent proposals to avoid repeating.
        mission_pillar: Current mission pillar focus.
        council_discussion: Summary of prior agent discussion.

    Returns:
        Proposal dict or None if no meaningful proposal.
    """
    if mission_pillar is None:
        mission_pillar = await select_mission_pillar()

    pillar_name = MISSION_PILLARS.get(mission_pillar, "Unknown")
    pillar_guidance = PILLAR_GUIDANCE.get(mission_pillar, "")

    valid_params = VALID_PARAMS.get(agent_name, [])

    prompt = PROMPT_TEMPLATE.format(
        agent_name=agent_name,
        performance_text=_format_performance(performance),
        trajectory_text=_format_trajectories(recent_trajectories),
        recent_proposals_text=_format_recent_proposals(recent_proposals),
        valid_params=", ".join(valid_params),
        current_mission_pillar=mission_pillar,
        pillar_name=pillar_name,
        pillar_guidance=pillar_guidance,
        council_discussion=council_discussion or "- no prior discussion",
        learned_context=learned_context or "- no past mutation history",
        existing_architecture=_load_existing_architecture(),
    )

    proposal = None
    try:
        from core.api_router import get_llm_router

        router = get_llm_router()
        response = await router.route_request(
            messages=[
                {"role": "system", "content": "Return only valid JSON. No markdown."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
            max_tokens=2000,
            tier="strong",
        )
        content = response.get("choices", [{}])[0].get("message", {}).get("content", "")
        content = content.strip()
        if content.startswith("```"):
            content = content.split("```", 2)[1]
            if content.startswith("json"):
                content = content[4:]
        content = content.strip()
        # Hard cap to avoid huge malformed blobs
        if len(content) > 12000:
            content = content[:12000]

        def _try_parse(raw: str):
            raw = raw.strip()
            if raw.startswith("{"):
                try:
                    proposal, _ = json.JSONDecoder().raw_decode(raw)
                    return proposal
                except Exception:
                    pass
            start = raw.find("{")
            if start >= 0:
                try:
                    proposal, _ = json.JSONDecoder().raw_decode(raw[start:])
                    return proposal
                except Exception:
                    pass
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group())
                except Exception:
                    pass
            return None

        proposal = _try_parse(content)

        # The model may ask to see one file first, so it can make an exact small edit
        wanted = proposal.get("read_first") if isinstance(proposal, dict) else None
        if isinstance(wanted, str):
            wanted = [wanted]
        if isinstance(wanted, list) and not proposal.get("proposed_changes"):
            shown_files = _readable_files(wanted)
            proposal = {"proposed_changes": {}}
            if shown_files:
                blocks = "\n".join(
                    f'<file path="{path}">\n{text}\n</file>' for path, text in shown_files.items()
                )
                shown = await router.route_request(
                    messages=[
                        {"role": "system", "content": "Return only valid JSON. No markdown."},
                        {
                            "role": "user",
                            "content": f"{prompt}\n\nYou asked to read {', '.join(shown_files)}.\n"
                            f"{blocks}\n"
                            'Now return the proposal JSON. To change these files use kind "patch".',
                        },
                    ],
                    temperature=0.2,
                    max_tokens=2000,
                    tier="strong",
                )
                shown_text = shown.get("choices", [{}])[0].get("message", {}).get("content", "")
                proposal = _try_parse(shown_text) or {"proposed_changes": {}}
        if proposal is None:
            try:
                router = get_llm_router()
                retry_response = await router.route_request(
                    messages=[
                        {
                            "role": "system",
                            "content": "Return ONLY a compact JSON object. No markdown, no extra text.",
                        },
                        {
                            "role": "user",
                            "content": 'Return JSON only: {"mutation_type":"tool_addition","description":"...","rationale":"...","proposed_changes":{"file_changes":[{"path":"tools/example.py","kind":"create","content":"..."}]},"risk_level":"low","expected_improvement":0.1}',
                        },
                    ],
                    temperature=0.0,
                    max_tokens=1200,
                )
                retry_content = (
                    retry_response.get("choices", [{}])[0].get("message", {}).get("content", "")
                )
                proposal = _try_parse(retry_content)
            except Exception:
                proposal = None
        if proposal is None:
            raise ValueError("Proposer returned invalid JSON")

        if not isinstance(proposal, dict):
            raise ValueError("Proposer returned non-dict JSON")

        proposal.setdefault("mutation_type", "parameter_adjustment")
        proposal.setdefault("description", "Auto-generated tuning")
        proposal.setdefault("rationale", "Performance-based proposer output")
        proposal.setdefault("risk_level", "medium")
        proposal.setdefault("expected_improvement", 0.1)
        proposal.setdefault("mission_pillar", mission_pillar)
        proposal.setdefault("agent_name", agent_name)

        changes = proposal.get("proposed_changes") or {}
        if not isinstance(changes, dict):
            changes = {}

        if not changes and "params" in proposal:
            changes = proposal.get("params") or {}
            if isinstance(changes, dict):
                proposal["proposed_changes"] = changes

        if not changes:
            return None

        file_changes_data = changes.get("file_changes")
        if isinstance(file_changes_data, list) and file_changes_data:
            valid_file_changes = []
            for fc in file_changes_data:
                if not isinstance(fc, dict):
                    continue
                fc_path = fc.get("path", "")
                denied = any(fc_path.startswith(d) for d in FILE_MUTATION_DENYLIST)
                if denied:
                    continue
                allowed = any(
                    fc_path.startswith(a) or fc_path == a for a in FILE_MUTATION_ALLOWLIST
                )
                if not allowed:
                    continue
                valid_file_changes.append(fc)
            if valid_file_changes:
                proposal["proposed_changes"] = {"file_changes": valid_file_changes}
            else:
                return None
        else:
            # Param-only proposals (no file_changes) are almost always noise.
            # Only allow if they contain explicit evidence of a real code change intent.
            filtered = {k: v for k, v in changes.items() if k in valid_params}
            if not filtered:
                return None
            prompt = filtered.get("system_prompt")
            if not (isinstance(prompt, str) and prompt.strip()):
                # Block param-only proposals: nothing reads the other settings
                print(
                    f"[PROPOSER] Rejected param-only proposal (no file_changes): {list(filtered.keys())}"
                )
                return None
            # The one setting agents actually read: let a prompt change through.
            proposal["proposed_changes"] = {"system_prompt": prompt}

        try:
            proposal["mutation_type"] = proposal["mutation_type"].lower().replace(" ", "_")
        except Exception:
            proposal["mutation_type"] = "parameter_adjustment"

        try:
            from core.mutation_validator import MutationValidator

            validator = MutationValidator()
            is_valid, reason = await validator.validate_proposal(proposal)
            if not is_valid:
                print(f"[PROPOSER] Rejected invalid mutation: {reason}")
                return None
        except Exception as exc:
            print(f"[PROPOSER] Validation error: {exc}")

        try:
            from core.mutation_deduplicator import get_deduplicator

            dedup = get_deduplicator()
            dedup_proposal = {
                "agent_name": agent_name,
                "mutation_type": proposal.get("mutation_type", "parameter_adjustment"),
                "description": proposal.get("description", ""),
                "proposed_changes": proposal.get("proposed_changes", {}),
            }
            should_propose = dedup.should_propose(dedup_proposal)
            if not should_propose:
                return None
        except Exception:
            pass

        # Mission Governor alignment check (must run BEFORE returning proposal)
        try:
            from core.mission_governor import get_mission_pillar, is_mission_aligned

            # Alignment is a label now, not a filter: tests decide whether a change is kept
            proposal["mission_aligned"] = bool(is_mission_aligned(proposal))
            if not proposal.get("mission_pillar"):
                changes = proposal.get("proposed_changes") or {}
                file_changes = changes.get("file_changes") or []
                first_path = None
                if isinstance(file_changes, list) and file_changes:
                    fc = file_changes[0]
                    if isinstance(fc, dict) and isinstance(fc.get("path"), str):
                        first_path = fc["path"]
                if first_path:
                    proposal["mission_pillar"] = get_mission_pillar(first_path)
            print(f"[PROPOSER] Accepted proposal: Pillar {proposal.get('mission_pillar')}")
        except Exception as exc:
            print(f"[PROPOSER] Mission alignment check error: {exc}")

        return proposal

    except Exception as exc:
        import traceback

        traceback.print_exc()
        print(f"[MUTATION PROPOSER] Fallback due to: {exc}")
        return None


class MutationProposer:
    def __init__(self):
        self.recent_proposals: List[Dict[str, Any]] = []

    def record_proposal(self, proposal: Dict[str, Any]):
        if proposal:
            self.recent_proposals.append(proposal)
            if len(self.recent_proposals) > RECENT_PROPOSALS_MAX:
                self.recent_proposals = self.recent_proposals[-RECENT_PROPOSALS_MAX:]
            try:
                from core.mutation_deduplicator import get_deduplicator

                get_deduplicator().record_proposed(proposal)
            except Exception:
                pass

    def get_recent_proposals(self) -> List[Dict[str, Any]]:
        return list(self.recent_proposals)
