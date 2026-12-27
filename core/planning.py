"""

Agent planning and tool use capabilities.

Enables agents to plan multi-step work, use tools, and execute code safely.

"""

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.agent_config import get_config_store
from core.api_router import _provider_temperature, get_llm_router
from core.editor_tool import execute_editor_action
from core.sandbox import execute_in_sandbox

PROJECT_ROOT = Path(__file__).resolve().parent.parent


TOOL_FORMATS = """Tool input formats:
- editor: READ <path> | LIST <dir> | CREATE <path>, newline, file content | WRITE <path>, newline, file content | PATCH <path>, newline, old text, a line with ---, new text
- shell_exec: a single shell command, not a description"""

# How much of one step's result the model is shown when it chooses the next step
MAX_OBSERVATION = 4000


def stepwise_enabled() -> bool:
    """Goals run one observed step at a time unless COUNCIL_PLAN_MODE=upfront."""
    return os.getenv("COUNCIL_PLAN_MODE", "stepwise") != "upfront"


# Prefixes core.sandbox uses to report failure
SANDBOX_ERRORS = ("ERROR:", "Command failed", "Command timed out", "Sandbox execution error")


class AgentPlanner:
    """Enables agents to create structured plans for multi-step work."""

    def __init__(self, agent_name: str):

        self.agent_name = agent_name

        self.config_store = get_config_store()

        self.llm_router = get_llm_router()

    def _get_temperature(self, context: str = "planning") -> float:

        try:

            return _provider_temperature(self.agent_name)

        except Exception:

            return 0.2

    async def create_plan(self, goal: str) -> Dict[str, Any]:
        """Create a structured plan for a goal."""

        config = self.config_store.get_active_with_defaults(self.agent_name)

        system_prompt = config.get("system_prompt", "")

        available_tools = config.get("allowed_tools", [])

        # Merge dynamically-registered tools into available list
        try:
            from tools.auto_discovery import get_available_tool_names

            registered_tools = get_available_tool_names()
            all_tools = sorted(set(available_tools + registered_tools))
        except Exception:
            all_tools = available_tools

        prompt = f"""

{system_prompt}



Goal: {goal}



Available tools: {', '.join(all_tools)}

Tool input formats ("action" only describes the step; "input" is what runs):

- editor: READ <path> | LIST <dir> | CREATE <path>, newline, file content | WRITE <path>, newline, file content | PATCH <path>, newline, old text, a line with ---, new text

- shell_exec: a single shell command, not a description




Respond exactly as:

<think>

[Break the goal into steps, choose tools, identify risks]

</think>

<action>

{{

  "steps": [

    {{

      "step": 1,

      "action": "description",

      "tool": "tool_name or null",

      "input": "exact tool input, see Tool input formats",

      "expected_output": "what this step produces"

    }}

  ],

  "total_steps": N,

  "estimated_complexity": "low|medium|high"

}}

</action>

"""

        try:

            from core.react import extract_react_parts

            response = await self.llm_router.route_request(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                temperature=self._get_temperature("planning"),
                tier="strong",
            )

            content = response.get("choices", [{}])[0].get("message", {}).get("content", "")

            content = content.strip()

            if content.startswith("```"):

                content = content.split("```", 2)[1]

                if content.startswith("json"):

                    content = content[4:]

            _reasoning, action_text = extract_react_parts(content)

            action_text = action_text.strip()

            if not action_text:

                return {
                    "goal": goal,
                    "error": "Failed to create plan: empty LLM response",
                    "status": "failed",
                }

            try:

                plan = json.loads(action_text)

            except Exception as e:

                return {
                    "goal": goal,
                    "error": f"Failed to create plan: {str(e)}",
                    "status": "failed",
                }

            return {
                "goal": goal,
                "plan": plan,
                "created_at": datetime.utcnow().isoformat(),
                "status": "created",
            }

        except Exception as e:

            return {"goal": goal, "error": f"Failed to create plan: {str(e)}", "status": "failed"}

    async def execute_step(self, step: Dict[str, Any], context: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a single step from a plan."""

        action = step.get("action", "")

        tool_name = step.get("tool")

        tool_input = step.get("input") or action
        if isinstance(tool_input, (dict, list)):
            tool_input = json.dumps(tool_input)

        result = {
            "step": step.get("step"),
            "action": action,
            "tool": tool_name,
            "status": "pending",
        }

        try:

            if tool_name == "shell_exec":

                sandbox_result = execute_in_sandbox(tool_input)
                result["output"] = sandbox_result
                if str(sandbox_result).startswith(SANDBOX_ERRORS):
                    result["status"] = "failed"
                    result["error"] = str(sandbox_result)[:500]
                else:
                    result["status"] = "completed"

            elif tool_name == "editor":

                editor_result = execute_editor_action(tool_input)

                result["output"] = json.dumps(editor_result, indent=2)

                result["status"] = "completed" if editor_result.get("success") else "failed"

                if not editor_result.get("success"):

                    result["error"] = editor_result.get("error", "Editor action failed")

            elif tool_name:

                # Try dispatching to any dynamically registered tool
                from tools.mcp_registry import _tool_registry

                if tool_name in _tool_registry:
                    tool_func = _tool_registry[tool_name]
                    try:
                        tool_result = tool_func.invoke(tool_input)
                        result["output"] = str(tool_result)
                        result["status"] = "completed"
                    except Exception as tool_err:
                        result["output"] = f"Tool '{tool_name}' error: {tool_err}"
                        result["status"] = "failed"
                        result["error"] = str(tool_err)
                else:
                    result["output"] = f"Unknown tool: {tool_name}"
                    result["status"] = "failed"
                    result["error"] = f"Tool '{tool_name}' not found in registry"

            else:

                config = self.config_store.get_active(self.agent_name)

                response = await self.llm_router.route_request(
                    messages=[
                        {"role": "system", "content": config.get("system_prompt", "")},
                        {"role": "user", "content": action},
                    ],
                    temperature=self._get_temperature("execution"),
                )

                content = response.get("choices", [{}])[0].get("message", {}).get("content", "")

                result["output"] = content

                result["status"] = "completed"

        except Exception as e:

            result["error"] = str(e)

            result["error_type"] = type(e).__name__

            result["status"] = "failed"

        return result

    async def execute_plan(self, plan: Dict[str, Any], run_gate: bool = True) -> Dict[str, Any]:
        """Execute all steps in a plan."""

        if plan.get("status") != "created":

            return {"error": "Plan not ready for execution"}

        steps = plan.get("plan", {}).get("steps", [])

        results = []

        context = {}

        for step in steps:

            result = await self.execute_step(step, context)

            results.append(result)

            if result["status"] == "failed":

                return {
                    "plan": plan,
                    "results": results,
                    "status": "failed",
                    "failed_at_step": step.get("step"),
                }

        # Run tests if any steps modified files
        files_modified = self._get_modified_files(results)
        test_result = None
        if files_modified and run_gate:
            test_result = self._run_post_goal_tests()
            if test_result and not test_result.get("passed"):
                # AUTO-ROLLBACK: revert the broken files
                rollback_result = self._rollback_files(files_modified)
                return {
                    "plan": plan,
                    "results": results,
                    "status": "failed",
                    "failed_reason": "post_goal_tests_failed",
                    "test_result": test_result,
                    "files_modified": files_modified,
                    "rollback": rollback_result,
                    "completed_at": datetime.utcnow().isoformat(),
                }

        return {
            "plan": plan,
            "results": results,
            "status": "completed",
            "files_modified": files_modified,
            "test_result": test_result,
            "completed_at": datetime.utcnow().isoformat(),
        }

    def _tool_names(self, config: Dict[str, Any]) -> List[str]:
        tools = list(config.get("allowed_tools", []))
        try:
            from tools.auto_discovery import get_available_tool_names

            tools = sorted(set(tools + get_available_tool_names()))
        except Exception:
            pass
        return tools

    @staticmethod
    def _describe_step(number: int, step: Dict[str, Any], result: Dict[str, Any]) -> str:
        """One line of history: what was run and what came back, readable by the model."""
        output = result.get("error") or result.get("output") or ""
        try:
            parsed = json.loads(output)
            if isinstance(parsed, dict) and isinstance(parsed.get("content"), str):
                output = parsed["content"]
        except (TypeError, ValueError):
            pass
        output = str(output)
        if len(output) > MAX_OBSERVATION:
            output = output[:MAX_OBSERVATION] + "\n[... cut ...]"
        ran = str(step.get("input") or "")[:300]
        return f"{number}. {step.get('tool')}: {ran}\n   result ({result.get('status')}):\n{output}"

    async def _next_step(self, goal: str, tools: List[str], history: List[str]) -> Dict[str, Any]:
        """Ask the model for the single next action, given everything seen so far."""
        config = self.config_store.get_active_with_defaults(self.agent_name)
        system_prompt = config.get("system_prompt", "")
        so_far = "\n\n".join(history) if history else "None yet."
        prompt = f"""{system_prompt}

Goal: {goal}

Available tools: {', '.join(tools)}
{TOOL_FORMATS}

Work one step at a time. You will be shown the result of each step before you choose the next.
Read a file before you change it. If a step failed, use its result to correct course.

Steps so far:
{so_far}

Reply exactly as:
<think>
[what the last result tells you, and what to do next]
</think>
<action>
{{"tool": "tool_name", "input": "exact tool input", "why": "short reason"}}
</action>
When the goal is met, or cannot be met, reply instead with:
<action>
{{"tool": "finish", "summary": "what was done"}}
</action>
"""
        try:
            from core.react import extract_react_parts

            response = await self.llm_router.route_request(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                temperature=self._get_temperature("planning"),
                tier="strong",
            )
            content = response.get("choices", [{}])[0].get("message", {}).get("content", "")
            _reasoning, action_text = extract_react_parts(content.strip())
            decision = json.loads(action_text.strip())
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}
        if not isinstance(decision, dict) or not decision.get("tool"):
            return {"error": "the action must be a JSON object that names a tool"}
        return decision

    async def run_goal(
        self, goal: str, max_steps: int = 10, run_gate: bool = True
    ) -> Dict[str, Any]:
        """Pursue a goal one step at a time, showing the model each result before the next step.

        Unlike create_plan + execute_plan, a failed step does not end the run: the model
        sees the failure and can try something else.
        """
        config = self.config_store.get_active_with_defaults(self.agent_name)
        tools = self._tool_names(config)
        results: List[Dict[str, Any]] = []
        history: List[str] = []
        unusable = 0
        status, summary, reason = "failed", None, "step limit reached"

        while len(results) < max_steps:
            decision = await self._next_step(goal, tools, history)
            if "error" in decision:
                unusable += 1
                history.append(f"(your last reply could not be used: {decision['error']})")
                if unusable >= 3:
                    reason = f"model replies could not be used: {decision['error']}"
                    break
                continue
            if decision["tool"] == "finish":
                status, summary, reason = "completed", str(decision.get("summary", "")), None
                break
            step = {
                "step": len(results) + 1,
                "action": str(decision.get("why") or decision["tool"]),
                "tool": decision["tool"],
                "input": decision.get("input") or "",
            }
            result = await self.execute_step(step, {})
            results.append(result)
            history.append(self._describe_step(step["step"], step, result))

        outcome: Dict[str, Any] = {
            "mode": "stepwise",
            "results": results,
            "status": status,
            "summary": summary,
            "files_modified": self._get_modified_files(results),
            "test_result": None,
            "completed_at": datetime.utcnow().isoformat(),
        }
        if reason:
            outcome["failed_reason"] = reason
        if outcome["files_modified"] and run_gate:
            outcome["test_result"] = self._run_post_goal_tests()
            if outcome["test_result"] and not outcome["test_result"].get("passed"):
                outcome["rollback"] = self._rollback_files(outcome["files_modified"])
                outcome["status"] = "failed"
                outcome["failed_reason"] = "post_goal_tests_failed"
        return outcome

    def _get_modified_files(self, results: List[Dict[str, Any]]) -> List[str]:
        """Extract list of files modified during plan execution."""
        modified = []
        for r in results:
            if r.get("tool") == "editor" and r.get("status") == "completed":
                try:
                    output = json.loads(r.get("output", "{}"))
                    if output.get("file_path"):
                        modified.append(output["file_path"])
                except (json.JSONDecodeError, TypeError):
                    pass
        return modified

    def _rollback_files(self, files: List[str]) -> Dict[str, Any]:
        """Git-checkout modified files to revert broken changes.

        This is the safety net: if the council writes code that breaks tests,
        we immediately revert those specific files to their last-known-good state.
        """
        reverted = []
        failed = []
        for filepath in files:
            try:
                result = subprocess.run(
                    ["git", "checkout", "HEAD", "--", filepath],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    cwd=str(PROJECT_ROOT),
                )
                if result.returncode == 0:
                    reverted.append(filepath)
                else:
                    # File might be new (not in git) — just delete it
                    full_path = PROJECT_ROOT / filepath
                    if full_path.exists():
                        full_path.unlink()
                        reverted.append(f"{filepath} (deleted, was new)")
                    else:
                        failed.append(filepath)
            except Exception as e:
                failed.append(f"{filepath}: {e}")

        print(f"  [ROLLBACK] Reverted {len(reverted)} files, {len(failed)} failed")
        return {
            "reverted": reverted,
            "failed": failed,
            "total_reverted": len(reverted),
        }

    def _run_post_goal_tests(self) -> Optional[Dict[str, Any]]:
        """Run test suite after goal execution to catch breakages.

        Strategy (fast-fail):
        1. Smoke imports first (2-5s) — catches syntax/import errors immediately
        2. Core integration tests — validates behavior
        3. Tool wiring tests — ensures new tools work
        """
        all_output = []
        all_errors = []

        # Phase 1: Smoke import test (FAST — catches 90% of council breakages)
        try:
            smoke = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "tests/test_smoke_imports.py",
                    "-x",
                    "--tb=short",
                    "-q",
                    "--timeout=30",
                ],
                capture_output=True,
                text=True,
                timeout=45,
                cwd=str(PROJECT_ROOT),
            )
            if smoke.returncode != 0:
                return {
                    "passed": False,
                    "phase": "smoke_imports",
                    "output": smoke.stdout[-2000:] if smoke.stdout else "",
                    "errors": smoke.stderr[-500:] if smoke.stderr else "",
                }
            all_output.append(smoke.stdout[-500:] if smoke.stdout else "")
        except subprocess.TimeoutExpired:
            return {
                "passed": False,
                "phase": "smoke_imports",
                "output": "",
                "errors": "Smoke test timed out",
            }
        except Exception as e:
            all_errors.append(f"Smoke phase skipped: {e}")

        # Phase 2: Integration + state tests
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "tests/test_integration.py",
                    "tests/test_state.py",
                    "tests/test_tool_wiring_integration.py",
                    "-m",
                    "not live",
                    "-x",
                    "--tb=short",
                    "-q",
                    "--timeout=60",
                ],
                capture_output=True,
                text=True,
                timeout=90,
                cwd=str(PROJECT_ROOT),
            )
            all_output.append(result.stdout[-1500:] if result.stdout else "")
            if result.returncode != 0:
                all_errors.append(result.stderr[-500:] if result.stderr else "")
                return {
                    "passed": False,
                    "phase": "integration",
                    "output": "\n".join(all_output),
                    "errors": "\n".join(all_errors),
                }
        except subprocess.TimeoutExpired:
            return {
                "passed": False,
                "phase": "integration",
                "output": "",
                "errors": "Integration tests timed out",
            }
        except Exception as e:
            all_errors.append(f"Integration phase skipped: {e}")

        return {
            "passed": True,
            "output": "\n".join(all_output)[-2000:],
            "errors": "\n".join(all_errors) if all_errors else "",
        }

    async def verify_goal(self, goal: str, execution_result: Dict[str, Any]) -> Dict[str, Any]:
        """Verify whether a goal was actually achieved by the execution.

        Uses LLM to assess whether the plan outputs satisfy the goal.

        Args:
            goal: The original goal description.
            execution_result: The result from execute_plan().

        Returns:
            Dict with verified (bool), confidence (float 0-1), reason (str).
        """
        if execution_result.get("status") != "completed":
            return {
                "verified": False,
                "confidence": 0.9,
                "reason": f"Execution failed: {execution_result.get('failed_reason', execution_result.get('status'))}",
            }

        # Build a summary of what was done
        steps_summary = []
        for r in execution_result.get("results", []):
            output = r.get("output", "")
            if len(output) > 500:
                output = output[:500] + "..."
            steps_summary.append(
                f"Step {r.get('step')}: {r.get('action', '')[:100]} → {r.get('status')} | Output: {output[:200]}"
            )

        files_modified = execution_result.get("files_modified", [])
        test_result = execution_result.get("test_result")

        verification_prompt = f"""You are verifying whether a goal was successfully achieved.

Goal: {goal}

Steps executed:
{chr(10).join(steps_summary)}

Files modified: {', '.join(files_modified) if files_modified else 'None'}
Tests passed: {test_result.get('passed') if test_result else 'Not run'}

Based on the execution results, was this goal ACTUALLY achieved?
Consider:
1. Did the steps produce meaningful output (not just placeholder text)?
2. Were files actually modified if the goal required changes?
3. Do the outputs align with what the goal asked for?

Respond with JSON only:
{{"verified": true/false, "confidence": 0.0-1.0, "reason": "brief explanation"}}
"""

        try:
            response = await self.llm_router.route_request(
                messages=[
                    {
                        "role": "system",
                        "content": "You are a goal verification agent. Be strict — only verify goals that show evidence of real completion.",
                    },
                    {"role": "user", "content": verification_prompt},
                ],
                temperature=0.1,
                tier="strong",
            )
            content = response.get("choices", [{}])[0].get("message", {}).get("content", "")
            content = content.strip()
            # Extract JSON from response
            if "```" in content:
                content = content.split("```")[1]
                if content.startswith("json"):
                    content = content[4:]
                content = content.strip()
            result = json.loads(content)
            return {
                "verified": bool(result.get("verified", False)),
                "confidence": float(result.get("confidence", 0.5)),
                "reason": str(result.get("reason", "No reason provided")),
            }
        except Exception as e:
            # If verification fails, be conservative — don't claim success
            return {
                "verified": False,
                "confidence": 0.3,
                "reason": f"Verification failed: {str(e)}",
            }


def get_available_tools_for_agent(agent_name: str) -> List[str]:
    """Get list of tools available to an agent based on config."""

    config_store = get_config_store()

    try:

        config = config_store.get_active(agent_name)

        return config.get("allowed_tools", [])

    except Exception:

        return []
