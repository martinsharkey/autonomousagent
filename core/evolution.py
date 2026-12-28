import asyncio
import fnmatch
import hashlib
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.communication import send_message
from core.mission_governor import get_mission_pillar
from core.mutation_deduplicator import get_deduplicator
from core.quota_monitor import quota_monitor
from governance.audit_log import log_event
from governance.consensus import ConsensusEngine
from governance.zero_trust import sign_payload, verify_payload

PROJECT_ROOT = Path(__file__).resolve().parent.parent

EVOLUTION_DIR = "evolution"
PENDING_APPROVAL_TTL_SECONDS = 3600
# Settings that agent code actually reads. A proposal that changes none of these does nothing.
EFFECTIVE_PARAMS = {"system_prompt"}
FILE_MUTATION_ALLOWLIST = [
    "agents/",
    "core/",
    "governance/",
    "tools/",
    "microbots/",
    "tests/",
    "evidence/",
    "providers.yaml",
    "README.md",
    "MISSION_PURPOSE.md",
    "MUTATIONS_ROADMAP.md",
    "TODO.md",
    "session_log.md",
]
FILE_MUTATION_DENYLIST = [
    ".env",
    ".env.",
    "secrets/",
    "core/zero_trust.py",
    "governance/zero_trust.py",
]


class MutationStatus(Enum):
    PROPOSED = "proposed"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    IMPLEMENTED = "implemented"
    FAILED = "failed"
    PROMOTED = "promoted"
    ROLLED_BACK = "rolled_back"


class MutationType(Enum):
    BEHAVIOR_CHANGE = "behavior_change"
    PROMPT_OPTIMIZATION = "prompt_optimization"
    TOOL_ADDITION = "tool_addition"
    PARAMETER_ADJUSTMENT = "parameter_adjustment"
    STRATEGY_EVOLUTION = "strategy_evolution"


MISSION_PILLARS = {
    1: "Recursive Self-Evolution",
    2: "Autonomous Resource Optimization",
    3: "Model Agnosticism",
    4: "Durable Local State",
    5: "Companion Alignment",
}


def _get_pillar_display(pillar: Optional[int]) -> str:
    if not pillar:
        return "Unmapped"
    return MISSION_PILLARS.get(pillar, f"Pillar {pillar}")


class Mutation:
    def __init__(
        self,
        agent_name: str,
        mutation_type: MutationType,
        description: str,
        rationale: str,
        proposed_changes: Dict[str, Any],
        expected_improvement: float,
        risk_level: str = "medium",
    ):
        self.mutation_id = str(uuid.uuid4())
        self.agent_name = agent_name
        self.mutation_type = mutation_type
        self.description = description
        self.rationale = rationale
        self.proposed_changes = proposed_changes
        self.expected_improvement = expected_improvement
        self.risk_level = risk_level
        self.status = MutationStatus.PROPOSED
        self.timestamp = datetime.utcnow().isoformat()
        self.approval_timestamp = None
        self.pending_approval_timestamp = None
        self.implementation_timestamp = None
        self.approved_by = None
        self.rejection_reason = None
        self.implementation_result = None
        self.signature = None
        self.mission_pillar = None
        self.mission_description = None
        self.quality_score = None
        self.quality_breakdown = None
        self.resource_impact = None
        self.rollout_state = None
        self.rollout_targets = []
        self.rollout_current_index = 0
        self.rollout_soak_cycles = 3
        self.rollout_soak_completed_cycles = 0
        self.rollout_baseline_score = None
        self.rollout_started_at = None
        self.rollout_completed_at = None
        self.votes = {}

    def to_dict(self) -> Dict:
        return {
            "mutation_id": self.mutation_id,
            "agent_name": self.agent_name,
            "mutation_type": self.mutation_type.value,
            "description": self.description,
            "rationale": self.rationale,
            "proposed_changes": self.proposed_changes,
            "expected_improvement": self.expected_improvement,
            "risk_level": self.risk_level,
            "status": self.status.value,
            "timestamp": self.timestamp,
            "approval_timestamp": self.approval_timestamp,
            "pending_approval_timestamp": self.pending_approval_timestamp,
            "implementation_timestamp": self.implementation_timestamp,
            "approved_by": self.approved_by,
            "rejection_reason": self.rejection_reason,
            "implementation_result": self.implementation_result,
            "signature": self.signature,
            "mission_pillar": self.mission_pillar,
            "mission_description": self.mission_description,
            "quality_score": self.quality_score,
            "quality_breakdown": self.quality_breakdown,
            "resource_impact": self.resource_impact,
            "rollout_state": self.rollout_state,
            "rollout_targets": self.rollout_targets,
            "rollout_current_index": self.rollout_current_index,
            "rollout_soak_cycles": self.rollout_soak_cycles,
            "rollout_soak_completed_cycles": self.rollout_soak_completed_cycles,
            "rollout_baseline_score": self.rollout_baseline_score,
            "rollout_started_at": self.rollout_started_at,
            "rollout_completed_at": self.rollout_completed_at,
            "votes": self.votes,
        }

    def _signing_payload(self) -> Dict:
        return {
            "mutation_id": self.mutation_id,
            "agent_name": self.agent_name,
            "mutation_type": self.mutation_type.value,
            "description": self.description,
            "rationale": self.rationale,
            "proposed_changes": self.proposed_changes,
            "expected_improvement": self.expected_improvement,
            "risk_level": self.risk_level,
            "status": self.status.value,
            "timestamp": self.timestamp,
            "approval_timestamp": self.approval_timestamp,
            "pending_approval_timestamp": self.pending_approval_timestamp,
            "implementation_timestamp": self.implementation_timestamp,
            "approved_by": self.approved_by,
            "rejection_reason": self.rejection_reason,
            "implementation_result": self.implementation_result,
            "mission_pillar": self.mission_pillar,
            "mission_description": self.mission_description,
            "quality_score": self.quality_score,
            "quality_breakdown": self.quality_breakdown,
            "resource_impact": self.resource_impact,
            "rollout_state": self.rollout_state,
            "rollout_targets": self.rollout_targets,
            "rollout_current_index": self.rollout_current_index,
            "rollout_soak_cycles": self.rollout_soak_cycles,
            "rollout_baseline_score": self.rollout_baseline_score,
            "rollout_started_at": self.rollout_started_at,
            "rollout_completed_at": self.rollout_completed_at,
        }

    def sign(self):
        payload = self._signing_payload()
        self.signature = sign_payload(payload)
        return self

    def system_reject(self, reason: str):
        self.status = MutationStatus.REJECTED
        self.rejection_reason = reason
        self.signature = "SYSTEM_REJECTED"
        self.approval_timestamp = datetime.now(timezone.utc).isoformat()
        return self

    def verify(self) -> bool:
        if not self.signature:
            return False
        payload = self._signing_payload()
        return verify_payload(payload, self.signature)

    def calculate_hash(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()


class EvolutionEngine:
    def __init__(self):
        self.evolution_dir = Path(EVOLUTION_DIR)
        self.evolution_dir.mkdir(parents=True, exist_ok=True)
        self.mutations_dir = self.evolution_dir / "mutations"
        self.mutations_dir.mkdir(parents=True, exist_ok=True)

        self.consensus = ConsensusEngine(["autobot", "alpha_evaluator", "beta_worker"])

        self.mutations: Dict[str, Mutation] = {}
        self.mutation_history: List[Dict] = []

        self._load_existing_mutations()

    def _load_existing_mutations(self):
        for mutation_file in self.mutations_dir.glob("mutation_*.json"):
            try:
                with open(mutation_file, "r") as f:
                    data = json.load(f)
                    mutation = Mutation(
                        agent_name=data["agent_name"],
                        mutation_type=MutationType(data["mutation_type"]),
                        description=data["description"],
                        rationale=data["rationale"],
                        proposed_changes=data["proposed_changes"],
                        expected_improvement=data["expected_improvement"],
                        risk_level=data.get("risk_level", "medium"),
                    )
                    mutation.mutation_id = data["mutation_id"]
                    mutation.status = MutationStatus(data["status"])
                    mutation.timestamp = data["timestamp"]
                    mutation.approval_timestamp = data.get("approval_timestamp")
                    mutation.implementation_timestamp = data.get("implementation_timestamp")
                    mutation.approved_by = data.get("approved_by")
                    mutation.rejection_reason = data.get("rejection_reason")
                    mutation.implementation_result = data.get("implementation_result")
                    mutation.signature = data.get("signature")
                    mutation.mission_pillar = data.get("mission_pillar")
                    mutation.mission_description = data.get("mission_description")
                    mutation.quality_score = data.get("quality_score")
                    mutation.quality_breakdown = data.get("quality_breakdown")
                    mutation.resource_impact = data.get("resource_impact")
                    mutation.rollout_state = data.get("rollout_state")
                    mutation.rollout_targets = data.get("rollout_targets", [])
                    mutation.rollout_current_index = data.get("rollout_current_index", 0)
                    mutation.rollout_soak_cycles = data.get("rollout_soak_cycles", 3)
                    mutation.rollout_baseline_score = data.get("rollout_baseline_score")
                    mutation.rollout_started_at = data.get("rollout_started_at")
                    mutation.rollout_completed_at = data.get("rollout_completed_at")

                    self.mutations[mutation.mutation_id] = mutation
            except Exception as e:
                print(f"[EVOLUTION] Error loading mutation {mutation_file}: {e}")

    def propose_mutation(
        self,
        agent_name: str,
        mutation_type: MutationType,
        description: str,
        rationale: str,
        proposed_changes: Dict[str, Any],
        expected_improvement: float,
        risk_level: str = "medium",
    ) -> Mutation:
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

        valid_keys = VALID_PARAMS.get(agent_name, [])
        code_mutation_keys = {"file_changes", "commit_message"}
        for key in proposed_changes.keys():
            if key in code_mutation_keys:
                continue
            if key not in valid_keys:
                raise ValueError(
                    f"Unknown parameter '{key}' for {agent_name}. "
                    f"Valid parameters: {valid_keys}"
                )

            if key == "temperature":
                raise ValueError(
                    "Temperature is now dynamic and cannot be set via mutation. "
                    "Use context-aware temperature selection instead."
                )

        # Block ANY mutation type that has no file_changes and only contains abstract params.
        # Previously this only blocked PARAMETER_ADJUSTMENT, letting STRATEGY_EVOLUTION
        # mutations with params like {"strategy": "adaptive"} loop forever at "proposed".
        has_file_changes = bool(
            proposed_changes.get("file_changes") if isinstance(proposed_changes, dict) else False
        )
        if not has_file_changes:
            # Check if all keys are just abstract parameters (no actionable code changes)
            non_param_keys = {
                k
                for k in proposed_changes.keys()
                if k not in valid_keys and k not in {"commit_message"}
            }
            if not non_param_keys and not (EFFECTIVE_PARAMS & set(proposed_changes)):
                # This is a param-only mutation with no file_changes — cannot be implemented
                mutation = Mutation(
                    agent_name=agent_name,
                    mutation_type=mutation_type,
                    description=f"Blocked abstract-only proposal: {description}",
                    rationale=rationale,
                    proposed_changes=proposed_changes,
                    expected_improvement=expected_improvement,
                    risk_level=risk_level,
                )
                mutation.system_reject("Abstract-only mutation blocked: no file_changes provided.")
                self._save_mutation(mutation)
                try:
                    get_deduplicator().defer_mutation(
                        mutation.to_dict(), "Abstract-only mutation blocked"
                    )
                except Exception:
                    pass
                log_event(
                    "mutation_blocked",
                    agent_name,
                    "evolution",
                    {
                        "mutation_id": mutation.mutation_id,
                        "reason": "Abstract-only mutation blocked (no file_changes)",
                        "mutation_type": str(mutation_type),
                    },
                )
                print(
                    f"[EVOLUTION] BLOCKED abstract-only mutation from {agent_name} (type={mutation_type.value}): {description}"
                )
                return mutation

        file_changes_data = (
            proposed_changes.get("file_changes") if isinstance(proposed_changes, dict) else None
        )
        if file_changes_data:
            if not isinstance(file_changes_data, list):
                raise ValueError("file_changes must be a list")
            for item in file_changes_data:
                if not isinstance(item, dict):
                    continue
                path = item.get("path", "")
                if not self._validate_file_change(path):
                    raise ValueError(f"File mutation path denied by policy: {path}")

        # --- Deduplication check: prevent repeated identical proposals ---
        from core.file_changes import new_code_without_tests

        untested = new_code_without_tests(proposed_changes.get("file_changes"), PROJECT_ROOT)
        if untested and os.getenv("COUNCIL_REQUIRE_TESTS", "1") != "0":
            mutation = Mutation(
                agent_name=agent_name,
                mutation_type=mutation_type,
                description=description,
                rationale=rationale,
                proposed_changes=proposed_changes,
                expected_improvement=expected_improvement,
                risk_level=risk_level,
            )
            mutation.system_reject(
                "New code needs a test in the same proposal (tests/test_<name>.py): "
                + ", ".join(untested)
            )
            self._save_mutation(mutation)
            print(f"[EVOLUTION] REJECTED: {mutation.mutation_id} - new code without a test")
            return mutation

        dedup_check_dict = {
            "agent_name": agent_name,
            "mutation_type": mutation_type.value,
            "description": description,
            "proposed_changes": proposed_changes,
        }
        deduplicator = get_deduplicator()
        if not deduplicator.should_propose(dedup_check_dict):
            mutation = Mutation(
                agent_name=agent_name,
                mutation_type=mutation_type,
                description=f"Deduplicated: {description}",
                rationale=rationale,
                proposed_changes=proposed_changes,
                expected_improvement=expected_improvement,
                risk_level=risk_level,
            )
            mutation.system_reject("Duplicate proposal blocked by deduplicator.")
            self._save_mutation(mutation)
            log_event(
                "mutation_blocked",
                agent_name,
                "evolution",
                {
                    "mutation_id": mutation.mutation_id,
                    "reason": "Duplicate proposal (deduplicator)",
                },
            )
            print(f"[EVOLUTION] DEDUPLICATED mutation from {agent_name}: {description[:60]}")
            return mutation

        mutation = Mutation(
            agent_name=agent_name,
            mutation_type=mutation_type,
            description=description,
            rationale=rationale,
            proposed_changes=proposed_changes,
            expected_improvement=expected_improvement,
            risk_level=risk_level,
        )

        pillar = self._classify_mutation_pillar(agent_name, proposed_changes, description)
        # The pillar is a label for reporting. A change is judged by tests, not by wording.
        mutation.mission_pillar = pillar
        mutation.mission_description = MISSION_PILLARS.get(pillar)

        mutation_dict = mutation.to_dict()
        quality_score = self.score_mutation(mutation_dict)
        mutation.quality_score = quality_score
        mutation.quality_breakdown = mutation_dict.get("quality_breakdown", {})

        resource_impact = self._estimate_resource_impact(proposed_changes)
        mutation.resource_impact = resource_impact

        primary_provider = "openrouter"
        if not quota_monitor.can_afford_mutation(
            primary_provider, resource_impact.get("api_calls_estimate", 0)
        ):
            mutation.system_reject(f"Quota exceeded: would exceed safe usage on {primary_provider}")
            self._save_mutation(mutation)
            try:
                get_deduplicator().defer_mutation(mutation, f"Quota exceeded on {primary_provider}")
            except Exception:
                pass
            log_event(
                "mutation_rejected",
                agent_name,
                "evolution",
                {
                    "mutation_id": mutation.mutation_id,
                    "reason": f"Quota exceeded on {primary_provider}",
                },
            )
            print(
                f"[EVOLUTION] REJECTED: {mutation.mutation_id} - Quota exceeded on {primary_provider}"
            )
            return mutation

        mutation.sign()

        self.mutations[mutation.mutation_id] = mutation
        self._save_mutation(mutation)
        get_deduplicator().record_proposed(
            {
                "agent_name": agent_name,
                "mutation_type": mutation_type.value,
                "description": description,
                "proposed_changes": proposed_changes,
            }
        )

        log_event(
            "mutation_proposed",
            agent_name,
            "evolution",
            {
                "mutation_id": mutation.mutation_id,
                "type": mutation_type.value,
                "description": description[:100],
                "risk_level": risk_level,
                "mission_pillar": pillar,
                "quality_score": quality_score,
            },
        )

        send_message(
            sender=agent_name,
            receiver="human",
            message_type="mutation_proposal",
            content=mutation.to_dict(),
            metadata={"source": "evolution_engine"},
        )

        print(f"[EVOLUTION] Mutation proposed by {agent_name}: {mutation.mutation_id}")
        print(f"[EVOLUTION]   Pillar: {MISSION_PILLARS.get(pillar)} | Score: {quality_score}")

        proposal_id = f"mutation_{mutation.mutation_id[:12]}"
        self.consensus.create_proposal(proposal_id, agent_name, description, proposed_changes)

        low_risk_auto_approve = risk_level == "low" and (quality_score or 0) >= 80
        if low_risk_auto_approve:
            other_agents = [
                a for a in ["autobot", "alpha_evaluator", "beta_worker"] if a != agent_name
            ]
            for other_agent in other_agents:
                self.consensus.cast_vote(
                    proposal_id,
                    other_agent,
                    "approve",
                    f"Low-risk auto-approval: quality score {quality_score}",
                )
            self.consensus.cast_vote(
                proposal_id,
                agent_name,
                "approve",
                f"Self-approval: low-risk mutation with quality score {quality_score}",
            )
            consensus_result = self.consensus.check_consensus(proposal_id)
            if consensus_result == "approved":
                mutation.status = MutationStatus.APPROVED
                mutation.approval_timestamp = datetime.utcnow().isoformat()
                mutation.approved_by = "consensus"
                self._save_mutation(mutation)

                log_event(
                    "mutation_consensus_approved",
                    agent_name,
                    "evolution",
                    {
                        "mutation_id": mutation.mutation_id,
                        "proposal_id": proposal_id,
                        "type": mutation_type.value,
                    },
                )

                send_message(
                    sender="consensus",
                    receiver=agent_name,
                    message_type="mutation_approved",
                    content={"mutation_id": mutation.mutation_id, "approved_by": "consensus"},
                    metadata={"source": "consensus_engine"},
                )

                print(f"[EVOLUTION] Mutation auto-approved by consensus: {mutation.mutation_id}")

                result = self.implement_mutation(mutation.mutation_id)

                if result.get("success"):
                    print(
                        f"[EVOLUTION] Mutation {mutation.mutation_id} auto-implemented by consensus"
                    )
                else:
                    print(
                        f"[EVOLUTION] Mutation {mutation.mutation_id} approved but implementation failed: {result.get('error')}"
                    )
            else:
                mutation.status = MutationStatus.PENDING_APPROVAL
                mutation.pending_approval_timestamp = datetime.utcnow().isoformat()
                self._save_mutation(mutation)
                print(f"[EVOLUTION] Mutation pending consensus (low-risk): {mutation.mutation_id}")
            try:
                running_loop = asyncio.get_running_loop()
                running_loop.create_task(
                    self._send_mutation_telegram(
                        mutation.mutation_id, "PENDING", agent_name, "EVOLUTION", mutation.to_dict()
                    )
                )
            except RuntimeError:
                pass
        else:
            mutation.status = MutationStatus.PENDING_APPROVAL
            mutation.pending_approval_timestamp = datetime.utcnow().isoformat()
            self._save_mutation(mutation)

            log_event(
                "mutation_pending_consensus",
                agent_name,
                "evolution",
                {
                    "mutation_id": mutation.mutation_id,
                    "proposal_id": proposal_id,
                    "consensus_result": "pending_real_votes",
                },
            )

            print(f"[EVOLUTION] Mutation pending real council votes: {mutation.mutation_id}")

            try:
                running_loop = asyncio.get_running_loop()
                running_loop.create_task(
                    self._send_mutation_telegram(
                        mutation.mutation_id, "PENDING", agent_name, "EVOLUTION", mutation.to_dict()
                    )
                )
            except RuntimeError:
                pass

        return mutation

    def request_approval(self, mutation_id: str) -> bool:
        if mutation_id not in self.mutations:
            return False

        mutation = self.mutations[mutation_id]

        if mutation.status != MutationStatus.PROPOSED:
            return False

        mutation.status = MutationStatus.PENDING_APPROVAL
        self._save_mutation(mutation)

        log_event(
            "mutation_approval_requested",
            mutation.agent_name,
            "evolution",
            {"mutation_id": mutation_id},
        )

        return True

    def approve_mutation(self, mutation_id: str, approved_by: str = "human") -> bool:
        if mutation_id not in self.mutations:
            return False

        mutation = self.mutations[mutation_id]

        if mutation.status not in [
            MutationStatus.PROPOSED,
            MutationStatus.PENDING_APPROVAL,
            MutationStatus.APPROVED,
        ]:
            return False

        mutation.status = MutationStatus.APPROVED
        mutation.approval_timestamp = datetime.utcnow().isoformat()
        mutation.approved_by = approved_by
        self._save_mutation(mutation)

        log_event(
            "mutation_approved",
            approved_by,
            "evolution",
            {"mutation_id": mutation_id, "agent": mutation.agent_name},
        )

        send_message(
            sender="human",
            receiver=mutation.agent_name,
            message_type="mutation_approved",
            content={"mutation_id": mutation_id, "approved_by": approved_by},
        )

        print(f"[EVOLUTION] Mutation approved: {mutation_id}")

        result = self.implement_mutation(mutation_id)

        if result.get("success"):
            print(f"[EVOLUTION] Mutation {mutation_id} implemented successfully")
        else:
            print(
                f"[EVOLUTION] Mutation {mutation_id} approved but implementation failed: {result.get('error')}"
            )

        return True

        return True

    def reject_mutation(self, mutation_id: str, reason: str, rejected_by: str = "human") -> bool:
        if mutation_id not in self.mutations:
            return False

        mutation = self.mutations[mutation_id]

        if mutation.status not in [MutationStatus.PROPOSED, MutationStatus.PENDING_APPROVAL]:
            return False

        mutation.status = MutationStatus.REJECTED
        mutation.rejection_reason = reason
        self._save_mutation(mutation)

        # Defer so it won't be re-proposed for 30 days
        try:
            get_deduplicator().defer_mutation(mutation, f"Rejected by {rejected_by}: {reason}")
        except Exception:
            pass

        log_event(
            "mutation_rejected",
            rejected_by,
            "evolution",
            {"mutation_id": mutation_id, "agent": mutation.agent_name, "reason": reason},
        )

        send_message(
            sender="human",
            receiver=mutation.agent_name,
            message_type="mutation_rejected",
            content={"mutation_id": mutation_id, "reason": reason, "rejected_by": rejected_by},
        )

        print(f"[EVOLUTION] Mutation rejected: {mutation_id}")

        return True

    def implement_mutation(self, mutation_id: str) -> Dict[str, Any]:
        if mutation_id not in self.mutations:
            return {"success": False, "error": "Mutation not found"}

        mutation = self.mutations[mutation_id]

        if mutation.status != MutationStatus.APPROVED:
            return {"success": False, "error": "Mutation not approved"}

        from core.git_guard import changes_paused

        if changes_paused():
            return {"success": False, "error": "Changes are paused by the operator"}

        try:
            result = self._apply_mutation(mutation)

            if not result.get("success"):
                mutation.status = MutationStatus.FAILED
                mutation.implementation_result = result
                self._save_mutation(mutation)
                try:
                    get_deduplicator().defer_mutation(
                        mutation, f"Implementation failed: {result.get('error', 'unknown')}"
                    )
                except Exception:
                    pass
                return {
                    "success": False,
                    "error": result.get("error", "Mutation application failed"),
                }

            # Saga pre-flight: syntax, imports, dependency checks before heavy tests
            try:
                from core.saga_test import run_saga_for_mutation

                saga_result = run_saga_for_mutation(mutation.to_dict())
                if not saga_result.get("passed"):
                    failed_step = saga_result.get("failed_step", "unknown")
                    saga_error = saga_result.get("error", "Saga pre-flight failed")
                    print(
                        f"[EVOLUTION] Saga pre-flight FAILED at step '{failed_step}': {saga_error}"
                    )
                    # Rollback and fail
                    rollback = self._rollback_mutation(mutation)
                    mutation.status = MutationStatus.FAILED
                    mutation.implementation_result = {
                        "applied": result,
                        "saga_failed": True,
                        "saga_step": failed_step,
                        "saga_error": saga_error,
                        "rollback": rollback,
                    }
                    self._save_mutation(mutation)
                    try:
                        get_deduplicator().defer_mutation(
                            mutation, f"Saga failed at {failed_step}: {saga_error[:80]}"
                        )
                    except Exception:
                        pass
                    return {
                        "success": False,
                        "error": f"Saga pre-flight failed at {failed_step}: {saga_error}",
                    }
            except ImportError:
                pass  # saga_test not available, skip pre-flight
            except Exception as saga_exc:
                print(f"[EVOLUTION] Saga pre-flight error (non-fatal): {saga_exc}")

            test_result = self._run_tests_after_mutation(mutation_id)
            metrics = self._measure_performance_change(mutation_id, test_result)
            verification = self._verify_mutation_success(mutation, metrics, test_result)
            if verification.get("success"):
                board = self._scoreboard_gate()
                if not board["passed"]:
                    verification = {
                        "success": False,
                        "reason": f"Scoreboard score fell: {board.get('before')} -> {board.get('after')}",
                        "scoreboard": board,
                    }

            if verification.get("success"):
                promotion = self._promote_mutation(mutation, metrics)
                mutation.status = MutationStatus.PROMOTED
                mutation.implementation_result = {
                    "applied": result,
                    "tests": test_result,
                    "metrics": metrics,
                    "promoted": promotion,
                }
            else:
                rollback = self._rollback_mutation(mutation)
                mutation.status = MutationStatus.ROLLED_BACK
                mutation.implementation_result = {
                    "applied": result,
                    "tests": test_result,
                    "metrics": metrics,
                    "reason_rollback": verification.get("reason"),
                    "rollback": rollback,
                }
                try:
                    get_deduplicator().defer_mutation(
                        mutation,
                        f"Rolled back: {verification.get('reason', 'verification failed')}",
                    )
                except Exception:
                    pass

            mutation.implementation_timestamp = datetime.utcnow().isoformat()
            self._save_mutation(mutation)

            pillar_name = _get_pillar_display(mutation.mission_pillar)
            log_event(
                "mutation_implemented",
                mutation.agent_name,
                "evolution",
                {
                    "mutation_id": mutation_id,
                    "status": mutation.status.value,
                    "verification": verification,
                    "mission_pillar": mutation.mission_pillar,
                    "pillar_name": pillar_name,
                },
            )

            send_message(
                sender=mutation.agent_name,
                receiver="human",
                message_type="mutation_implemented",
                content={
                    "mutation_id": mutation_id,
                    "status": mutation.status.value,
                    "result": result,
                    "verification": verification,
                    "timestamp": mutation.implementation_timestamp,
                    "mission_pillar": mutation.mission_pillar,
                    "pillar_name": pillar_name,
                    "description": mutation.description,
                    "commit_hash": result.get("commit_hash"),
                    "branch": result.get("branch"),
                    "merged_to_main": result.get("merged_to_main"),
                },
            )

            print(
                f"[EVOLUTION] Mutation {mutation.status.value}: {mutation_id} (Pillar {mutation.mission_pillar}: {pillar_name})"
            )

            return {
                "success": mutation.status == MutationStatus.PROMOTED,
                "error": (
                    None
                    if mutation.status == MutationStatus.PROMOTED
                    else verification.get("reason")
                ),
                "result": result,
                "verification": verification,
            }

        except Exception as e:
            self._rollback_mutation(mutation)
            mutation.status = MutationStatus.FAILED
            mutation.implementation_result = {"error": str(e)}
            self._save_mutation(mutation)
            try:
                get_deduplicator().defer_mutation(
                    mutation, f"Exception during implementation: {str(e)[:100]}"
                )
            except Exception:
                pass

            log_event(
                "mutation_failed",
                mutation.agent_name,
                "evolution",
                {
                    "mutation_id": mutation_id,
                    "error": str(e),
                },
            )

            return {"success": False, "error": str(e)}

    def _proposal_tests(self, mutation_id: str) -> List[str]:
        """Test files the proposal itself brings; the gate runs them too."""
        mutation = self.mutations.get(mutation_id)
        changes = (mutation.proposed_changes or {}) if mutation else {}
        files = changes.get("file_changes") if isinstance(changes, dict) else None
        return [
            fc["path"]
            for fc in (files if isinstance(files, list) else [])
            if isinstance(fc, dict)
            and str(fc.get("path", "")).startswith("tests/")
            and str(fc.get("path", "")).endswith(".py")
            and fc.get("kind") != "delete"
        ]

    def _scoreboard_score(self, run: bool) -> Optional[float]:
        """The latest scoreboard score; with run=True, measure it now first."""
        import subprocess

        if run:
            done = subprocess.run(
                [sys.executable, "-m", "scoreboard.run"],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=1800,
            )
            if done.returncode != 0:
                return None
        try:
            latest = PROJECT_ROOT / "scoreboard" / "results" / "latest.json"
            return float(json.loads(latest.read_text(encoding="utf-8"))["score"])
        except Exception:
            return None

    def _scoreboard_gate(self) -> Dict[str, Any]:
        """With COUNCIL_SCOREBOARD_GATE=1, a change must not lower the scoreboard score.

        One task of slack is allowed, because a model does not answer the same way twice.
        """
        if os.getenv("COUNCIL_SCOREBOARD_GATE") != "1":
            return {"passed": True, "skipped": True}
        before = self._scoreboard_score(run=False)
        after = self._scoreboard_score(run=True)
        if after is None:
            return {
                "passed": False,
                "before": before,
                "after": None,
                "reason": "scoreboard run failed",
            }
        passed = before is None or after >= before - 0.1
        return {"passed": passed, "before": before, "after": after}

    def _run_tests_after_mutation(self, mutation_id: str) -> Dict[str, Any]:
        import subprocess

        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "tests/test_mutation_end_to_end.py",
                    "tests/test_integration.py",
                    "tests/test_council_unanimous_voting.py",
                    "tests/test_control_plane_e2e.py",
                    *self._proposal_tests(mutation_id),
                    "-m",
                    "not live",
                    "-v",
                    "--tb=short",
                    "-q",
                    "--timeout=60",
                ],
                capture_output=True,
                text=True,
                timeout=120,
                cwd=str(PROJECT_ROOT),
            )
            return {
                "passed": result.returncode == 0,
                "output": result.stdout[-2000:] if result.stdout else "",
                "errors": result.stderr[-1000:] if result.stderr else "",
                "timestamp": datetime.utcnow().isoformat(),
            }
        except subprocess.TimeoutExpired:
            return {
                "passed": False,
                "output": "",
                "errors": "Test suite timed out after 120s",
                "timestamp": datetime.utcnow().isoformat(),
            }
        except Exception as e:
            return {
                "passed": False,
                "output": "",
                "errors": str(e),
                "timestamp": datetime.utcnow().isoformat(),
            }

    def _measure_performance_change(
        self, mutation_id: str, test_result: Dict[str, Any]
    ) -> Dict[str, Any]:
        mutation = self.mutations.get(mutation_id)
        if not mutation:
            return {"error": "Mutation not found"}

        baseline = mutation.quality_score or 0.5
        current = baseline
        try:
            from core.evaluation import run_evaluation_suite

            agent_name = mutation.agent_name
            current_version = mutation.implementation_result.get("applied", {}).get("version")
            if current_version:
                eval_result = run_evaluation_suite(agent_name, current_version)
                current = eval_result.get("score", baseline)
        except Exception:
            pass

        deltas = {
            "baseline_score": baseline,
            "current_score": current,
            "score_change": current - baseline,
            "tests_passed": test_result.get("passed", False),
        }

        return {
            "baseline": baseline,
            "current": current,
            "deltas": deltas,
            "timestamp": datetime.utcnow().isoformat(),
        }

    def _verify_mutation_success(
        self, mutation: Mutation, metrics: Dict[str, Any], test_result: Dict[str, Any]
    ) -> Dict[str, Any]:
        success = True
        reasons = []

        if not test_result.get("passed"):
            success = False
            reasons.append(f"Tests failed: {test_result.get('errors', 'unknown')[:100]}")

        deltas = metrics.get("deltas", {})
        score_change = deltas.get("score_change", 0)
        if score_change < -0.1:
            success = False
            reasons.append(f"Score regression: {score_change:+.2f}")

        if not reasons:
            reasons.append("All criteria met")

        return {
            "success": success,
            "reason": " | ".join(reasons),
            "metrics": deltas,
        }

    def _promote_mutation(self, mutation: Mutation, metrics: Dict[str, Any]) -> Dict[str, Any]:
        import subprocess

        try:
            branch = f"mutation/{mutation.mutation_id[:12]}"
            repo_path = PROJECT_ROOT
            from core import git_guard
            from core.git_guard import git_writes_allowed, main_pushes_allowed

            has_branch = (repo_path / ".git").exists() and subprocess.run(
                ["git", "show-ref", "--verify", f"refs/heads/{branch}"],
                cwd=repo_path,
                capture_output=True,
            ).returncode == 0
            if git_writes_allowed() and has_branch and not main_pushes_allowed():
                # The change passed the gate. Publish it for review; the operator merges it.
                push = subprocess.run(
                    ["git", "push", "origin", branch], cwd=repo_path, capture_output=True, text=True
                )
                pr = {"opened": False, "error": (push.stderr or "push failed").strip()[:500]}
                if push.returncode == 0:
                    pr = git_guard.open_pull_request(
                        repo_path,
                        branch,
                        f"Council mutation {mutation.mutation_id[:12]}: {mutation.description[:60]}",
                        f"{mutation.rationale}\n\nRisk: {mutation.risk_level}. Tests passed before this was opened.",
                    )
                subprocess.run(["git", "checkout", "main"], cwd=repo_path, capture_output=True)
                return {
                    "promoted": True,
                    "awaiting_merge": True,
                    "branch": branch,
                    "pull_request": pr.get("url"),
                    "pull_request_error": pr.get("error"),
                    "improvement": metrics.get("deltas"),
                    "timestamp": datetime.utcnow().isoformat(),
                }
            if main_pushes_allowed() and (repo_path / ".git").exists():
                subprocess.run(
                    ["git", "checkout", "main"],
                    cwd=repo_path,
                    capture_output=True,
                )
                subprocess.run(
                    ["git", "pull", "origin", "main"],
                    cwd=repo_path,
                    capture_output=True,
                )
                subprocess.run(
                    ["git", "merge", branch, "--ff-only"],
                    cwd=repo_path,
                    capture_output=True,
                )
                subprocess.run(
                    ["git", "push", "origin", "main"],
                    cwd=repo_path,
                    capture_output=True,
                )
            # Blue/green deployment: validate and apply changes
            changed_files = []
            if hasattr(mutation, "target_file") and mutation.target_file:
                changed_files = [mutation.target_file]
            elif hasattr(mutation, "files_changed") and mutation.files_changed:
                changed_files = mutation.files_changed

            # Trigger blue/green update (validates before switching)
            try:
                from core.auto_update import post_promote_update

                loop = asyncio.get_running_loop()
                loop.create_task(post_promote_update(mutation.mutation_id, changed_files))
            except RuntimeError:
                # No running event loop - use hot-reload directly
                from core.hot_reload import reload_changed_modules, verify_reload_health

                reload_result = reload_changed_modules(changed_files)
                if not reload_result["success"]:
                    healthy, health_err = verify_reload_health()
                    if not healthy:
                        print(
                            f"[EVOLUTION] Hot-reload failed and health check failed: {health_err}"
                        )
                        return {
                            "promoted": False,
                            "error": f"Hot-reload failed: {health_err}",
                            "reload_result": reload_result,
                        }

            return {
                "promoted": True,
                "branch_merged": branch,
                "improvement": metrics.get("deltas"),
                "timestamp": datetime.utcnow().isoformat(),
            }
        except Exception as e:
            return {
                "promoted": False,
                "error": str(e),
                "timestamp": datetime.utcnow().isoformat(),
            }

    def _rollback_mutation(self, mutation: Mutation) -> Dict[str, Any]:
        import subprocess

        try:
            branch = f"mutation/{mutation.mutation_id[:12]}"
            repo_path = PROJECT_ROOT
            from core.git_guard import git_writes_allowed

            if git_writes_allowed() and (repo_path / ".git").exists():
                subprocess.run(
                    ["git", "checkout", "main"],
                    cwd=repo_path,
                    capture_output=True,
                )
                subprocess.run(
                    ["git", "pull", "origin", "main"],
                    cwd=repo_path,
                    capture_output=True,
                )
                subprocess.run(
                    ["git", "branch", "-D", branch],
                    cwd=repo_path,
                    capture_output=True,
                )
            return {
                "rolled_back": True,
                "branch_deleted": branch,
                "timestamp": datetime.utcnow().isoformat(),
            }
        except Exception as e:
            return {
                "rolled_back": False,
                "error": str(e),
                "timestamp": datetime.utcnow().isoformat(),
            }

    def _apply_mutation(self, mutation: Mutation) -> Dict[str, Any]:
        {
            "mutation_id": mutation.mutation_id,
            "agent": mutation.agent_name,
            "type": mutation.mutation_type.value,
            "changes_applied": [],
            "timestamp": datetime.utcnow().isoformat(),
        }

        proposed_changes = mutation.proposed_changes or {}
        file_changes_data = (
            proposed_changes.get("file_changes") if isinstance(proposed_changes, dict) else None
        )

        if file_changes_data:
            return self._apply_file_mutation(
                mutation, file_changes_data, proposed_changes.get("commit_message")
            )

        return self._apply_config_mutation(mutation)

    def _apply_file_mutation(
        self, mutation: Mutation, file_changes_data: Any, commit_message: Optional[str]
    ) -> Dict[str, Any]:
        result = {
            "mutation_id": mutation.mutation_id,
            "agent": mutation.agent_name,
            "type": mutation.mutation_type.value,
            "execution": "code",
            "changes_applied": [],
            "timestamp": datetime.utcnow().isoformat(),
            "success": False,
        }

        proposed_changes = mutation.proposed_changes or {}
        if not isinstance(proposed_changes, dict):
            proposed_changes = {}

        try:
            from core.file_changes import expand_file_changes
            from core.mutation_safety_gate import check_mutation_safety, requires_operator_approval

            # Small edits become whole files here, so every check sees the real result
            expanded, reason = expand_file_changes(
                file_changes_data if isinstance(file_changes_data, list) else [], PROJECT_ROOT
            )
            is_safe = expanded is not None
            if is_safe:
                file_changes_data = expanded
                is_safe, reason = check_mutation_safety({"file_changes": expanded})
            if is_safe and requires_operator_approval({"file_changes": expanded}):
                if (getattr(mutation, "approved_by", None) or "council") == "council":
                    is_safe, reason = False, "Critical file: needs operator approval (/approve)"
            if not is_safe:
                result["safety_blocked"] = True
                result["safety_reason"] = reason
                result["promotion"] = "blocked"
                result["merged_to_main"] = False
                log_event(
                    "mutation_blocked",
                    mutation.agent_name,
                    "safety_gate",
                    {
                        "mutation_id": mutation.mutation_id,
                        "reason": reason,
                    },
                )
                return result
        except Exception as exc:
            result["safety_error"] = str(exc)

        try:
            import subprocess

            from core.git_guard import git_writes_allowed

            if not git_writes_allowed():
                raise RuntimeError("Code mutations need COUNCIL_ALLOW_GIT_WRITES=1")
            repo_path = PROJECT_ROOT
            if not (repo_path / ".git").exists():
                raise RuntimeError(f"Not a git repository: {repo_path}")

            branch = f"mutation/{mutation.mutation_id[:12]}"
            branch_check = subprocess.run(
                ["git", "show-ref", "--verify", f"refs/heads/{branch}"],
                cwd=repo_path,
                capture_output=True,
                text=True,
            )
            if branch_check.returncode == 0:
                subprocess.run(
                    ["git", "checkout", branch], cwd=repo_path, check=True, capture_output=True
                )
            else:
                subprocess.run(
                    ["git", "checkout", "-b", branch],
                    cwd=repo_path,
                    check=True,
                    capture_output=True,
                )

            if isinstance(file_changes_data, list):
                for item in file_changes_data:
                    if isinstance(item, dict):
                        path = item.get("path")
                        content = item.get("content")
                        kind = item.get("kind", "edit")
                        if not path:
                            continue
                        target = repo_path / path
                        if kind == "delete":
                            if target.exists():
                                target.unlink()
                                result["changes_applied"].append({"path": path, "kind": "delete"})
                        else:
                            target.parent.mkdir(parents=True, exist_ok=True)
                            # Validate Python syntax BEFORE writing
                            if path.endswith(".py") and content:
                                try:
                                    import ast as _ast

                                    _ast.parse(content)
                                except SyntaxError as syn_err:
                                    result["syntax_errors"] = result.get("syntax_errors", [])
                                    result["syntax_errors"].append(
                                        {
                                            "path": path,
                                            "error": f"Line {syn_err.lineno}: {syn_err.msg}",
                                        }
                                    )
                                    continue  # Skip writing broken Python
                            target.write_text(content or "", encoding="utf-8")
                            result["changes_applied"].append({"path": path, "kind": kind})

            changed_paths = [c["path"] for c in result["changes_applied"]]
            if not changed_paths:
                raise RuntimeError("No file changes could be applied")
            subprocess.run(
                ["git", "add", "-A", "--"] + changed_paths,
                cwd=repo_path,
                check=True,
                capture_output=True,
            )
            from core.council_git_identity import council_commit_args

            message = commit_message or f"Auto-apply mutation {mutation.mutation_id[:12]}"
            subprocess.run(
                ["git", "commit"] + council_commit_args(message),
                cwd=repo_path,
                check=True,
                capture_output=True,
                text=True,
            )
            commit_hash = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=repo_path,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()[:12]
            result["commit_hash"] = commit_hash
            from core.git_guard import main_pushes_allowed

            direct = main_pushes_allowed()
            result["promotion"] = "committed"
            result["merged_to_main"] = False
            result["push"] = ""
            merge = None
            if direct:
                result["push"] = subprocess.run(
                    ["git", "push", "origin", branch],
                    cwd=repo_path,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout
                subprocess.run(
                    ["git", "checkout", "main"], cwd=repo_path, check=True, capture_output=True
                )
                merge = subprocess.run(
                    ["git", "merge", branch, "--no-edit"],
                    cwd=repo_path,
                    check=False,
                    capture_output=True,
                    text=True,
                )
            # Otherwise stay on the branch: the test gate runs here and promotion opens a pull request.
            if merge is None:
                pass
            elif merge.returncode == 0:
                subprocess.run(
                    ["git", "push", "origin", "main"],
                    cwd=repo_path,
                    check=True,
                    capture_output=True,
                    text=True,
                )
                result["promotion"] = "committed"
                result["merged_to_main"] = True
            else:
                result["promotion"] = "committed"
                result["merged_to_main"] = False
                result["merge_error"] = merge.stderr or merge.stdout
                try:
                    subprocess.run(
                        ["git", "merge", "--abort"],
                        cwd=repo_path,
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                except Exception:
                    pass

            result["branch"] = branch

            log_event(
                "code_mutation_committed",
                mutation.agent_name,
                "evolution",
                {
                    "mutation_id": mutation.mutation_id,
                    "branch": branch,
                    "changes": len(result["changes_applied"]),
                },
            )

            if direct:

                subprocess.run(
                    ["git", "checkout", "main"], cwd=repo_path, check=True, capture_output=True
                )

        except Exception as e:
            result["error"] = str(e)
            result["status"] = "failed"
            result["success"] = False
            try:
                if not git_writes_allowed():
                    raise RuntimeError("git writes disabled")
                self._revert_applied_files(repo_path, result.get("changes_applied", []))
                subprocess.run(
                    ["git", "checkout", "main"], cwd=repo_path, check=True, capture_output=True
                )
            except Exception:
                pass
        finally:
            if "error" not in result:
                # Post-apply verification: check that new .py files are importable
                result["success"] = True
                try:
                    for change in result.get("changes_applied", []):
                        path = change.get("path", "")
                        if path.endswith(".py") and change.get("kind") in (
                            "create",
                            "modify",
                            None,
                        ):
                            # Convert file path to module path and try importing
                            module_path = (
                                path.removesuffix(".py").replace("/", ".").replace("\\", ".")
                            )
                            if module_path.endswith("."):
                                module_path = module_path[:-1]
                            # Remove .py suffix properly
                            if module_path.endswith(".py"):
                                module_path = module_path[:-3]
                            try:
                                # A fresh interpreter in the repository: no stale modules
                                check = subprocess.run(
                                    [sys.executable, "-c", f"import {module_path}"],
                                    cwd=str(PROJECT_ROOT),
                                    capture_output=True,
                                    text=True,
                                    timeout=60,
                                )
                                if check.returncode != 0:
                                    raise ImportError(check.stderr.strip()[-200:])
                            except Exception as import_err:
                                result["import_warnings"] = result.get("import_warnings", [])
                                result["import_warnings"].append(
                                    {
                                        "path": path,
                                        "module": module_path,
                                        "error": str(import_err)[:200],
                                    }
                                )
                    # If ALL new files failed to import, mark as degraded
                    if result.get("import_warnings") and len(result["import_warnings"]) == len(
                        result.get("changes_applied", [])
                    ):
                        result["success"] = False
                        result["failure_reason"] = "All new files failed import verification"
                except Exception:
                    pass  # Don't let verification crash the whole flow

        return result

    @staticmethod
    def _revert_applied_files(repo_path, changes) -> None:
        """Undo only the files this mutation wrote; other uncommitted work is left alone."""
        import subprocess

        for change in changes:
            path = change.get("path")
            if not path:
                continue
            subprocess.run(
                ["git", "reset", "-q", "HEAD", "--", path], cwd=repo_path, capture_output=True
            )
            restored = subprocess.run(
                ["git", "checkout", "HEAD", "--", path], cwd=repo_path, capture_output=True
            )
            if restored.returncode != 0:
                (repo_path / path).unlink(missing_ok=True)

    def _apply_config_mutation(self, mutation: Mutation) -> Dict[str, Any]:
        from core.agent_config import get_config_store
        from core.evaluation import run_evaluation_suite

        config_store = get_config_store()

        result = {
            "mutation_id": mutation.mutation_id,
            "agent": mutation.agent_name,
            "type": mutation.mutation_type.value,
            "execution": "config",
            "changes_applied": [],
            "timestamp": datetime.utcnow().isoformat(),
            "success": False,
        }

        proposed_changes = mutation.proposed_changes or {}
        if isinstance(proposed_changes, dict):
            try:
                from core.mutation_safety_gate import check_mutation_safety

                is_safe, reason = check_mutation_safety(proposed_changes)
                if not is_safe:
                    result["safety_blocked"] = True
                    result["safety_reason"] = reason
                    result["promotion"] = "blocked"
                    return result
            except Exception as exc:
                result["safety_error"] = str(exc)

        try:
            current_config = config_store.get_active(mutation.agent_name)
            current_version = current_config.get("version", "v1.0.0")

            new_version = config_store.create_version(
                agent_name=mutation.agent_name,
                changes=mutation.proposed_changes,
                parent_version=current_version,
                mutation_id=mutation.mutation_id,
            )

            result["changes_applied"].append(
                {
                    "type": mutation.mutation_type.value,
                    "description": mutation.description,
                    "new_version": new_version,
                    "parent_version": current_version,
                    "status": "created",
                }
            )

            eval_results = run_evaluation_suite(mutation.agent_name, new_version)
            result["evaluation"] = eval_results

            previous_score = current_config.get("last_eval_score", 0.5)
            new_score = eval_results.get("score", 0.0)
            tolerance = 0.05

            if new_score >= previous_score - tolerance:
                config_store.promote(mutation.agent_name, new_version)
                result["promotion"] = "promoted"
                result["score_improvement"] = new_score - previous_score
                result["success"] = True
                mutation.rollout_state = "canary"
                from core.rollout import _fleet_targets as _get_fleet_targets

                mutation.rollout_targets = _get_fleet_targets(mutation.agent_name)
                mutation.rollout_current_index = 0
                mutation.rollout_started_at = datetime.now(timezone.utc).isoformat()
                self._save_mutation(mutation)
            else:
                config_store.rollback(mutation.agent_name, current_version)
                result["promotion"] = "rolled_back"
                result["score_regression"] = new_score - previous_score
                result["success"] = True
                self._save_mutation(mutation)

            try:
                import subprocess

                repo_path = PROJECT_ROOT
                proposed_changes = mutation.proposed_changes or {}
                if "temperature" in proposed_changes:
                    result["git_commit"] = False
                    result["git_commit_error"] = (
                        "Blocked autonomous commit: temperature mutations are disabled"
                    )
                    return result
                from core.git_guard import main_pushes_allowed

                if main_pushes_allowed() and (repo_path / ".git").exists():
                    subprocess.run(
                        ["git", "add", "agent_configs/", "versions/"],
                        cwd=repo_path,
                        check=True,
                        capture_output=True,
                    )
                    from core.council_git_identity import council_commit_args

                    commit_msg = f"Autonomous config mutation {mutation.mutation_id[:12]}: {mutation.description[:50]}"
                    subprocess.run(
                        ["git", "commit"] + council_commit_args(commit_msg),
                        cwd=repo_path,
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    result["git_commit"] = True
            except Exception as exc:
                result["git_commit_error"] = str(exc)

            return result

        except Exception as e:
            result["error"] = str(e)
            result["status"] = "failed"
            result["success"] = False
            return result

    def _save_mutation(self, mutation: Mutation):
        # Ensure directory exists before writing
        self.mutations_dir.mkdir(parents=True, exist_ok=True)

        mutation_file = self.mutations_dir / f"mutation_{mutation.mutation_id}.json"
        with open(mutation_file, "w") as f:
            json.dump(mutation.to_dict(), f, indent=2)

        # Sync significant status changes to central roadmap
        try:
            from core.roadmap_sync import SYNC_STATUSES, sync_to_roadmap

            if mutation.status.value in SYNC_STATUSES:
                sync_to_roadmap(mutation.to_dict())
        except Exception as exc:
            print(f"[EVOLUTION] Roadmap sync failed (non-fatal): {exc}")

    def get_mutation(self, mutation_id: str) -> Optional[Mutation]:
        return self.mutations.get(mutation_id)

    def get_agent_mutations(self, agent_name: str, status: MutationStatus = None) -> List[Mutation]:
        mutations = [m for m in self.mutations.values() if m.agent_name == agent_name]

        if status:
            mutations = [m for m in mutations if m.status == status]

        return sorted(mutations, key=lambda m: m.timestamp, reverse=True)

    def get_pending_approvals(self) -> List[Mutation]:
        self.expire_pending_approvals()
        self.expire_stale_proposed()
        return [m for m in self.mutations.values() if m.status == MutationStatus.PENDING_APPROVAL]

    def get_promoted_mutations(self, agent_name: str = None, limit: int = 5) -> List[Mutation]:
        mutations = list(self.mutations.values())
        if agent_name:
            mutations = [m for m in mutations if m.agent_name == agent_name]
        promoted = [
            m
            for m in mutations
            if m.status in (MutationStatus.PROMOTED, MutationStatus.IMPLEMENTED)
        ]
        return sorted(promoted, key=lambda m: m.timestamp, reverse=True)[:limit]

    def get_failed_mutations(self, agent_name: str = None, limit: int = 5) -> List[Mutation]:
        mutations = list(self.mutations.values())
        if agent_name:
            mutations = [m for m in mutations if m.agent_name == agent_name]
        failed = [
            m for m in mutations if m.status in (MutationStatus.ROLLED_BACK, MutationStatus.FAILED)
        ]
        return sorted(failed, key=lambda m: m.timestamp, reverse=True)[:limit]

    def expire_pending_approvals(self) -> None:
        expired_ids = []
        for mutation in self.mutations.values():
            if mutation.status != MutationStatus.PENDING_APPROVAL:
                continue
            if not mutation.pending_approval_timestamp:
                continue
            try:
                pending_since = datetime.fromisoformat(mutation.pending_approval_timestamp)
            except ValueError:
                continue
            if (datetime.utcnow() - pending_since).total_seconds() > PENDING_APPROVAL_TTL_SECONDS:
                expired_ids.append(mutation.mutation_id)

        for mutation_id in expired_ids:
            mutation = self.mutations.get(mutation_id)
            if not mutation:
                continue
            mutation.status = MutationStatus.REJECTED
            mutation.rejection_reason = "Pending approval expired (TTL)"
            self._save_mutation(mutation)
            try:
                get_deduplicator().defer_mutation(mutation, "Pending approval expired (TTL)")
            except Exception:
                pass

            log_event(
                "mutation_approval_expired",
                mutation.agent_name,
                "evolution",
                {
                    "mutation_id": mutation_id,
                    "reason": "Pending approval expired (TTL)",
                },
            )

            print(f"[EVOLUTION] Mutation approval expired: {mutation_id}")

    def expire_stale_proposed(self) -> int:
        """Reject mutations stuck at 'proposed' for >48 hours (never reached voting).

        This cleans up legacy mutations from before the auto-advance-to-pending logic.
        Returns count of expired mutations.
        """
        STALE_PROPOSED_HOURS = 48
        expired_count = 0

        for mutation in list(self.mutations.values()):
            if mutation.status != MutationStatus.PROPOSED:
                continue
            try:
                proposed_time = datetime.fromisoformat(mutation.timestamp)
            except (ValueError, TypeError):
                continue

            age_hours = (datetime.utcnow() - proposed_time).total_seconds() / 3600
            if age_hours > STALE_PROPOSED_HOURS:
                mutation.status = MutationStatus.REJECTED
                mutation.rejection_reason = (
                    f"Stale: stuck at proposed for {int(age_hours)}h (never reached voting)"
                )
                self._save_mutation(mutation)
                try:
                    get_deduplicator().defer_mutation(mutation, "Stale proposed - never voted on")
                except Exception:
                    pass
                expired_count += 1

        if expired_count > 0:
            print(
                f"[EVOLUTION] Expired {expired_count} stale proposed mutations (>48h without voting)"
            )

        return expired_count

    async def _send_mutation_telegram(
        self,
        mutation_id: str,
        status: str,
        agent_name: str,
        speaker: str = "EVOLUTION",
        mutation: Optional[Dict[str, Any]] = None,
    ) -> None:
        try:
            from core.telegram import get_telegram_bot

            bot = get_telegram_bot()
            if bot.bot_token and bot.chat_id:
                await bot.send_mutation_notification(
                    mutation_id=mutation_id,
                    status=status,
                    agent_name=agent_name,
                    speaker=speaker,
                    mutation=mutation,
                )
        except Exception as exc:
            print(f"[EVOLUTION] Telegram notification failed: {exc}")

    async def collect_council_votes(
        self, mutation_id: str, discussion_context: Optional[str] = None
    ) -> Dict[str, Any]:
        if mutation_id not in self.mutations:
            return {"success": False, "error": "Mutation not found"}

        mutation = self.mutations[mutation_id]
        if mutation.status != MutationStatus.PENDING_APPROVAL:
            return {"success": False, "error": "Mutation not pending approval"}

        proposal_id = f"mutation_{mutation_id[:12]}"
        if proposal_id not in self.consensus.proposals:
            self.consensus.create_proposal(
                proposal_id,
                mutation.agent_name,
                mutation.description,
                mutation.proposed_changes,
            )

        council_agents = ["autobot", "alpha_evaluator", "beta_worker"]
        voter_roles = {
            "autobot": "Autobot",
            "alpha_evaluator": "Alpha Evaluator",
            "beta_worker": "Beta Worker",
        }

        votes = {}
        for agent_name in council_agents:
            discussion_block = ""
            if discussion_context:
                discussion_block = f"\nCouncil discussion context:\n{discussion_context}\n"
            prompt = f"""{voter_roles[agent_name]}, evaluate this mutation proposal for the council.{discussion_block}

MUTATION PROPOSAL:
- ID: {mutation.mutation_id}
- Type: {mutation.mutation_type.value}
- Description: {mutation.description}
- Rationale: {mutation.rationale}
- Proposed Changes: {json.dumps(mutation.proposed_changes)}
- Risk Level: {mutation.risk_level}
- Expected Improvement: {mutation.expected_improvement}

Respond exactly as:
<think>
[Your reasoning about this mutation]
</think>
<action>
{{"vote": "approve" or "reject", "reasoning": "brief reason"}}
</action>"""

            vote_value = "reject"
            vote_reason = "No usable vote returned"
            try:
                from core.api_router import get_llm_router
                from core.react import extract_react_parts

                router = get_llm_router()
                response = await router.route_request(
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "You are a council voting member. "
                                "Return only valid JSON inside <action>. "
                                "Do not include markdown fences."
                            ),
                        },
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.2,
                )
                content = response.get("choices", [{}])[0].get("message", {}).get("content", "")
                content = content.strip()
                if content.startswith("```"):
                    content = content.split("```", 2)[1]
                    if content.startswith("json"):
                        content = content[4:]
                reasoning, action_text = extract_react_parts(content)
                decision = json.loads(action_text)
                vote_value = str(decision.get("vote", "")).strip().lower()
                if vote_value != "approve":
                    vote_value = "reject"
                vote_reason = decision.get("reasoning", "No reasoning provided")
            except Exception as exc:
                print(f"[EVOLUTION] Council vote fallback for {agent_name}: {exc}")

            votes[agent_name] = {"vote": vote_value, "reason": vote_reason}
            self.consensus.cast_vote(proposal_id, agent_name, vote_value, vote_reason)
            log_event(
                "council_vote_cast",
                agent_name,
                "evolution",
                {
                    "mutation_id": mutation_id,
                    "proposal_id": proposal_id,
                    "vote": vote_value,
                    "reason": vote_reason,
                },
            )

        mutation.votes = votes
        self._save_mutation(mutation)

        consensus_result = self.consensus.check_consensus(proposal_id)

        if consensus_result == "approved":
            mutation.status = MutationStatus.APPROVED
            mutation.approval_timestamp = datetime.utcnow().isoformat()
            mutation.approved_by = "council"
            self._save_mutation(mutation)

            log_event(
                "mutation_consensus_approved",
                mutation.agent_name,
                "evolution",
                {
                    "mutation_id": mutation_id,
                    "proposal_id": proposal_id,
                    "votes": votes,
                },
            )

            send_message(
                sender="consensus",
                receiver=mutation.agent_name,
                message_type="mutation_approved",
                content={"mutation_id": mutation_id, "approved_by": "council"},
                metadata={"source": "consensus_engine", "votes": votes},
            )

            print(f"[EVOLUTION] Mutation approved by council: {mutation_id}")
            await self._send_mutation_telegram(
                mutation_id, "APPROVED", mutation.agent_name, "GOVERNANCE", mutation.to_dict()
            )
            result = self.implement_mutation(mutation_id)
            if result.get("success"):
                print(f"[EVOLUTION] Mutation {mutation_id} implemented successfully")
            else:
                print(
                    f"[EVOLUTION] Mutation {mutation_id} approved but implementation failed: {result.get('error')}"
                )

            return {"success": True, "result": result, "votes": votes, "consensus": "approved"}

        mutation.rejection_reason = "Council rejected"
        mutation.status = MutationStatus.REJECTED
        self._save_mutation(mutation)
        try:
            get_deduplicator().defer_mutation(mutation, "Council rejected via governance vote")
        except Exception:
            pass

        log_event(
            "mutation_rejected",
            mutation.agent_name,
            "evolution",
            {
                "mutation_id": mutation_id,
                "proposal_id": proposal_id,
                "votes": votes,
            },
        )

        print(f"[EVOLUTION] Mutation rejected by council: {mutation_id}")
        await self._send_mutation_telegram(
            mutation_id, "REJECTED", mutation.agent_name, "GOVERNANCE", mutation.to_dict()
        )
        return {
            "success": False,
            "error": "Council rejected",
            "votes": votes,
            "consensus": "rejected",
        }

    def get_evolution_stats(self) -> Dict[str, Any]:
        stats = {
            "total_mutations": len(self.mutations),
            "by_status": {},
            "by_agent": {},
            "by_type": {},
        }

        for mutation in self.mutations.values():
            status_key = mutation.status.value
            stats["by_status"][status_key] = stats["by_status"].get(status_key, 0) + 1

            agent_key = mutation.agent_name
            stats["by_agent"][agent_key] = stats["by_agent"].get(agent_key, 0) + 1

            type_key = mutation.mutation_type.value
            stats["by_type"][type_key] = stats["by_type"].get(type_key, 0) + 1

        return stats

    def advance_rollout(self, mutation_id: str) -> Dict[str, Any]:
        from core.rollout import advance_rollout as _advance

        mutation = self.get_mutation(mutation_id)
        if not mutation:
            return {"success": False, "error": "Mutation not found"}
        return _advance(mutation)

    def rollout_status(self, mutation_id: str) -> Dict[str, Any]:
        from core.rollout import rollout_status as _status

        mutation = self.get_mutation(mutation_id)
        if not mutation:
            return {"success": False, "error": "Mutation not found"}
        return _status(mutation)

    def _classify_mutation_pillar(
        self, agent_name: str, proposed_changes: Dict[str, Any], description: str
    ) -> Optional[int]:
        """Classify mutation into a mission pillar using path mapping + keyword fallback."""
        # Try path-based classification first (for file_changes mutations)
        file_changes = proposed_changes.get("file_changes") or []
        if isinstance(file_changes, list):
            for fc in file_changes:
                if isinstance(fc, dict):
                    path = fc.get("path", "")
                    pillar = get_mission_pillar(path)
                    if pillar:
                        return pillar

        # Keyword-based fallback for parameter-only mutations
        text = f"{description} {' '.join(str(v) for v in proposed_changes.values())}".lower()
        pillar_keywords = {
            1: [
                "self-evolve",
                "self-improve",
                "learn",
                "optimize",
                "feedback",
                "mutation",
                "evolution",
                "temperature",
                "prompt",
                "strategy",
                "adaptive",
                "tuning",
                "performance",
                "success rate",
            ],
            2: [
                "cost",
                "cheap",
                "free",
                "failover",
                "groq",
                "cloud",
                "provider",
                "resource",
                "quota",
                "rate limit",
                "cooldown",
                "cache",
                "batch",
            ],
            3: [
                "provider",
                "model",
                "agnostic",
                "fallback",
                "ollama",
                "cloud-first",
                "router",
                "tool",
                "scrape",
                "research",
                "discovery",
            ],
            4: [
                "persist",
                "sqlite",
                "database",
                "checkpoint",
                "store",
                "recovery",
                "state",
                "memory",
                "durable",
                "integrity",
            ],
            5: [
                "telegram",
                "human",
                "operator",
                "command",
                "interface",
                "steer",
                "notification",
                "companion",
            ],
        }

        best_pillar = None
        best_score = 0
        for pillar_num, keywords in pillar_keywords.items():
            matches = sum(1 for kw in keywords if kw in text)
            if matches > best_score:
                best_score = matches
                best_pillar = pillar_num

        # Default to pillar 1 (self-evolution) if no keywords match
        # since proposing a mutation IS self-evolution by definition
        return best_pillar if best_pillar else 1

    def _validate_file_change(self, file_path: str) -> bool:
        for denied in FILE_MUTATION_DENYLIST:
            if fnmatch.fnmatch(file_path, denied):
                return False
        for allowed in FILE_MUTATION_ALLOWLIST:
            if fnmatch.fnmatch(file_path, allowed):
                return True
            if allowed.endswith("/") and file_path.startswith(allowed):
                return True
        return False

    def _estimate_resource_impact(self, proposed_changes: Dict[str, Any]) -> Dict[str, Any]:
        """Estimate resource impact of a mutation."""
        impact = {
            "api_calls_estimate": 0,
            "providers_affected": [],
            "quota_impact_percent": 0.0,
            "risk_level": "low",
        }

        if "temperature" in proposed_changes:
            impact["api_calls_estimate"] += 5
            impact["providers_affected"] = ["openrouter", "groq", "deepseek"]

        if "system_prompt" in proposed_changes:
            impact["api_calls_estimate"] += 20
            impact["providers_affected"] = ["openrouter", "groq", "deepseek"]
            impact["risk_level"] = "medium"

        if "max_retries" in proposed_changes:
            impact["api_calls_estimate"] += 10
            impact["providers_affected"] = ["openrouter", "groq", "deepseek"]

        if impact["api_calls_estimate"] > 50:
            impact["risk_level"] = "high"
            impact["quota_impact_percent"] = min(
                100.0, (impact["api_calls_estimate"] / 1000.0) * 100
            )

        return impact

    def score_mutation(self, mutation_obj: Dict) -> int:
        """Score a mutation 0-100. Only propose if > 60."""
        pillar = mutation_obj.get("mission_pillar")
        proposed_changes = mutation_obj.get("proposed_changes", {})
        description = mutation_obj.get("description", "")

        alignment = self._score_alignment(pillar, description, proposed_changes)
        gain = self._estimate_performance_gain(mutation_obj)
        risk = 100 - self._assess_risk(mutation_obj)
        testability = self._rate_testability(mutation_obj)

        final_score = int(alignment * 0.40 + gain * 0.30 + risk * 0.20 + testability * 0.10)

        mutation_obj["quality_score"] = final_score
        mutation_obj["quality_breakdown"] = {
            "alignment": alignment,
            "performance_gain": gain,
            "risk_safety": risk,
            "testability": testability,
        }

        return final_score

    def _score_alignment(
        self, pillar: Optional[int], description: str, proposed_changes: Dict[str, Any]
    ) -> int:
        if pillar is None:
            return 0
        MISSION_PILLARS.get(pillar, "")
        text = f"{description} {' '.join(str(v) for v in proposed_changes.values())}".lower()
        pillar_keywords = {
            1: [
                "self-evolve",
                "self-improve",
                "learn",
                "optimize",
                "feedback",
                "mutation",
                "evolution",
            ],
            2: ["cost", "cheap", "free", "failover", "groq", "cloud", "provider", "resource"],
            3: ["provider", "model", "agnostic", "fallback", "ollama", "cloud-first", "router"],
            4: ["persist", "sqlite", "database", "checkpoint", "store", "recovery", "state"],
            5: ["telegram", "human", "operator", "command", "interface", "steer", "notification"],
        }
        keywords = pillar_keywords.get(pillar, [])
        matches = sum(1 for kw in keywords if kw in text)
        return min(100, int(40 + (matches / max(len(keywords), 1)) * 60))

    def _estimate_performance_gain(self, mutation_obj: Dict) -> int:
        past_similar = self.find_similar_mutations(mutation_obj)
        if not past_similar:
            return 50
        improvements = [
            m.expected_improvement for m in past_similar if m.expected_improvement is not None
        ]
        if not improvements:
            return 50
        avg_gain = sum(improvements) / len(improvements)
        score = 50 + (avg_gain * 100)
        return max(0, min(100, int(score)))

    def _assess_risk(self, mutation_obj: Dict) -> int:
        risk_level = mutation_obj.get("risk_level", "medium")
        risk_map = {"low": 20, "medium": 50, "high": 80}
        base_score = risk_map.get(risk_level, 50)

        proposed_changes = mutation_obj.get("proposed_changes", {})
        risky_params = ["system_prompt", "prompt", "code", "function", "class"]
        extra_risk = sum(
            5 for k in proposed_changes if any(rp in str(k).lower() for rp in risky_params)
        )

        return min(100, base_score + extra_risk)

    def _rate_testability(self, mutation_obj: Dict) -> int:
        proposed_changes = mutation_obj.get("proposed_changes", {})
        if not proposed_changes:
            return 30

        testable_types = {
            "parameter_adjustment": 80,
            "prompt_optimization": 70,
            "behavior_change": 60,
            "tool_addition": 50,
            "strategy_evolution": 40,
        }
        mutation_type = mutation_obj.get("mutation_type", "behavior_change")
        base_score = testable_types.get(mutation_type, 50)

        if "temperature" in proposed_changes or "max_retries" in proposed_changes:
            base_score = min(100, base_score + 20)

        return base_score

    def find_similar_mutations(self, mutation_obj: Dict) -> List[Mutation]:
        description = mutation_obj.get("description", "").lower()
        similar = []
        for m in self.mutations.values():
            if m.description and description:
                words_a = set(description.split())
                words_b = set(m.description.lower().split())
                if words_a and words_b:
                    overlap = len(words_a & words_b) / max(len(words_a | words_b), 1)
                    if overlap > 0.3:
                        similar.append(m)
        return similar

    def update_roadmap(self) -> None:
        """Update MUTATIONS_ROADMAP.md with current mutation rankings."""
        mutations = list(self.mutations.values())
        mutations.sort(key=lambda m: m.quality_score or 0, reverse=True)
        top = mutations[:10]

        promoted = [
            m
            for m in mutations
            if m.status in (MutationStatus.PROMOTED, MutationStatus.IMPLEMENTED)
        ][:5]
        rejected = [m for m in mutations if m.status == MutationStatus.REJECTED][:5]

        with open("MUTATIONS_ROADMAP.md", "w", encoding="utf-8") as f:
            f.write("# Autonomous Mutation Roadmap\n\n")
            f.write(f"**Last Updated**: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}\n")
            f.write(f"**Total Proposed**: {len(set(m.mutation_id for m in mutations))}\n")
            f.write("**Top Candidates**: Top 10 by quality score\n\n")

            f.write("## Next Mutations to Evaluate (Top 10)\n\n")
            f.write("| Rank | ID | Pillar | Description | Quality Score | Resource | Status |\n")
            f.write("|------|----|--------|-------------|--------------|----------|--------|\n")
            for rank, m in enumerate(top, 1):
                pillar = f"Pillar {m.mission_pillar}" if m.mission_pillar else "N/A"
                score = m.quality_score if m.quality_score is not None else "N/A"
                resource = "N/A"
                if m.resource_impact:
                    risk = m.resource_impact.get("risk_level", "low")
                    calls = m.resource_impact.get("api_calls_estimate", 0)
                    resource = f"{risk} ({calls} calls)"
                f.write(
                    f"| {rank} | {m.mutation_id[:12]} | {pillar} | {m.description[:40]} | {score} | {resource} | {m.status.value} |\n"
                )

            f.write("\n## Quota Status\n\n")
            f.write("| Provider | Daily Limit | Used Today | Available |\n")
            f.write("|----------|-------------|------------|----------|\n")
            try:
                from core.quota_monitor import quota_monitor

                quota_status = quota_monitor.get_status()
                if quota_status:
                    for provider_name in sorted(quota_status.keys()):
                        data = quota_status[provider_name]
                        f.write(
                            f"| {provider_name.title()} | {data['limit']} | {data['used']} | {data['available']} |\n"
                        )
                else:
                    f.write("| OpenRouter | 1000 | ~450 | ~550 |\n")
                    f.write("| Groq | 1000 | ~200 | ~800 |\n")
                    f.write("| DeepSeek | 1000 | ~100 | ~900 |\n")
            except Exception:
                f.write("| OpenRouter | 1000 | ~450 | ~550 |\n")
                f.write("| Groq | 1000 | ~200 | ~800 |\n")
                f.write("| DeepSeek | 1000 | ~100 | ~900 |\n")
            f.write("\n> High-cost mutations (>50 API calls) are paused if quota exceeds 80%.\n")

            f.write("\n## In Progress (Approved by Council)\n\n")
            f.write("| ID | Description | Approved | Started | Tests |\n")
            f.write("|----|-------------|----------|---------|-------|\n")
            approved = [m for m in mutations if m.status == MutationStatus.APPROVED][:5]
            for m in approved:
                f.write(
                    f"| {m.mutation_id[:12]} | {m.description[:40]} | {m.approved_by or 'N/A'} | {m.approval_timestamp[:10] if m.approval_timestamp else 'N/A'} | Running |\n"
                )

            f.write("\n## Completed & Promoted\n\n")
            f.write("| ID | Description | Completed | Result | Metrics |\n")
            f.write("|----|-------------|-----------|--------|--------|\n")
            for m in promoted:
                result = m.implementation_result or {}
                score_improvement = result.get("score_improvement", "N/A")
                if isinstance(score_improvement, float):
                    score_improvement = f"+{score_improvement:.1%}"
                f.write(
                    f"| {m.mutation_id[:12]} | {m.description[:40]} | {m.implementation_timestamp[:10] if m.implementation_timestamp else 'N/A'} | Success | Accuracy: {score_improvement} |\n"
                )

            f.write("\n## Rejected\n\n")
            f.write("| ID | Description | Reason | Score |\n")
            f.write("|----|-------------|--------|-------|\n")
            for m in rejected:
                score = m.quality_score if m.quality_score is not None else "N/A"
                f.write(
                    f"| {m.mutation_id[:12]} | {m.description[:40]} | {m.rejection_reason or 'N/A'} | {score} |\n"
                )

            f.write("\n---\n\n")
            f.write("## How This Works\n\n")
            f.write("1. Council proposes mutation\n")
            f.write("2. Mutation engine scores it (0-100)\n")
            f.write("3. If score >= 60, added to evaluation queue\n")
            f.write("4. Ranked by score\n")
            f.write("5. Operator approves -> moves to In Progress\n")
            f.write("6. Evaluation completes -> moves to Completed or rejected\n")
            f.write("7. File auto-updates every 30 minutes\n")

    def auto_commit_roadmap(self) -> None:
        """Commit MUTATIONS_ROADMAP.md if changed. Push requires operator approval."""
        try:
            import subprocess

            status = subprocess.run(
                ["git", "status", "--porcelain", "MUTATIONS_ROADMAP.md"],
                capture_output=True,
                text=True,
            )
            if status.returncode == 0 and status.stdout.strip():
                subprocess.run(["git", "add", "MUTATIONS_ROADMAP.md"], check=True)
                from core.council_git_identity import council_commit_args

                subprocess.run(
                    ["git", "commit"] + council_commit_args("Auto-update MUTATIONS_ROADMAP.md"),
                    check=True,
                )
                print(
                    "[EVOLUTION] MUTATIONS_ROADMAP.md auto-committed. Push requires operator approval."
                )
        except Exception as e:
            print(f"[EVOLUTION] Failed to auto-commit roadmap: {e}")

    def roadmap_update_loop(self) -> None:
        """Background daemon that updates MUTATIONS_ROADMAP.md every 30 minutes."""
        import time

        print("[EVOLUTION] Roadmap update daemon started (30-minute interval)")
        while True:
            try:
                self.update_roadmap()
                self.auto_commit_roadmap()
            except Exception as e:
                print(f"[EVOLUTION] Roadmap update error: {e}")
            time.sleep(1800)

    async def roadmap_update_loop_async(self, stop_event: Optional[Any] = None) -> None:
        """Async version of roadmap_update_loop for use with asyncio."""
        import asyncio

        print("[EVOLUTION] Roadmap update daemon started (30-minute interval)")
        while not (stop_event and stop_event.is_set()):
            try:
                self.update_roadmap()
                self.auto_commit_roadmap()
            except Exception as e:
                print(f"[EVOLUTION] Roadmap update error: {e}")
            await asyncio.sleep(1800)


_evolution_engine = None


def get_evolution_engine() -> EvolutionEngine:
    global _evolution_engine
    if _evolution_engine is None:
        _evolution_engine = EvolutionEngine()
    return _evolution_engine


def propose_mutation(
    agent_name: str,
    mutation_type: MutationType,
    description: str,
    rationale: str,
    proposed_changes: Dict[str, Any],
    expected_improvement: float,
    risk_level: str = "medium",
) -> Mutation:
    engine = get_evolution_engine()
    return engine.propose_mutation(
        agent_name,
        mutation_type,
        description,
        rationale,
        proposed_changes,
        expected_improvement,
        risk_level,
    )


def approve_mutation(mutation_id: str, approved_by: str = "human") -> bool:
    engine = get_evolution_engine()
    return engine.approve_mutation(mutation_id, approved_by)


def reject_mutation(mutation_id: str, reason: str, rejected_by: str = "human") -> bool:
    engine = get_evolution_engine()
    return engine.reject_mutation(mutation_id, reason, rejected_by)


def implement_mutation(mutation_id: str) -> Dict[str, Any]:
    engine = get_evolution_engine()
    return engine.implement_mutation(mutation_id)


def get_pending_approvals() -> List[Mutation]:
    engine = get_evolution_engine()
    return engine.get_pending_approvals()


def get_evolution_stats() -> Dict[str, Any]:
    engine = get_evolution_engine()
    return engine.get_evolution_stats()


def advance_rollout(mutation_id: str) -> Dict[str, Any]:
    engine = get_evolution_engine()
    return engine.advance_rollout(mutation_id)


def rollout_status(mutation_id: str) -> Dict[str, Any]:
    engine = get_evolution_engine()
    return engine.rollout_status(mutation_id)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Evolution engine for agent self-modification")
    parser.add_argument("--stats", action="store_true", help="Show evolution statistics")
    parser.add_argument("--pending", action="store_true", help="Show pending approvals")
    parser.add_argument("--agent", help="Show mutations for specific agent")

    args = parser.parse_args()

    if args.stats:
        stats = get_evolution_stats()
        print(json.dumps(stats, indent=2))
    elif args.pending:
        pending = get_pending_approvals()
        for mutation in pending:
            print(f"\nMutation: {mutation.mutation_id}")
            print(f"  Agent: {mutation.agent_name}")
            print(f"  Type: {mutation.mutation_type.value}")
            print(f"  Description: {mutation.description}")
            print(f"  Expected Improvement: {mutation.expected_improvement}")
    elif args.agent:
        engine = get_evolution_engine()
        mutations = engine.get_agent_mutations(args.agent)
        for mutation in mutations:
            print(f"\nMutation: {mutation.mutation_id}")
            print(f"  Status: {mutation.status.value}")
            print(f"  Type: {mutation.mutation_type.value}")
            print(f"  Description: {mutation.description}")
    else:
        parser.print_help()
