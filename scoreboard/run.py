"""Run the scoreboard: python -m scoreboard.run [--agent NAME] [--only id,id]

Each task gets its own empty folder under scoreboard/workspace/. The agent plans and
acts through the normal planner. The result is decided by the task's own check, and the
model's opinion of its work is recorded next to it so the two can be compared.
"""

import argparse
import asyncio
import json
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from scoreboard.tasks import TASKS, Task

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = PROJECT_ROOT / "scoreboard" / "workspace"
RESULTS = PROJECT_ROOT / "scoreboard" / "results"


async def _run_task(task: Task, agent: str) -> Dict[str, Any]:
    from core.planning import AgentPlanner

    workdir = WORKSPACE / task.id
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True)
    task.setup(workdir)
    goal = task.goal.replace("{w}", workdir.relative_to(PROJECT_ROOT).as_posix())

    row: Dict[str, Any] = {"id": task.id, "kind": task.kind, "error": None}
    row.update(planned=False, executed=None, model_claimed_success=None)
    started = time.monotonic()
    try:
        planner = AgentPlanner(agent)
        plan = await planner.create_plan(goal)
        row["planned"] = plan.get("status") == "created"
        if row["planned"]:
            outcome = await planner.execute_plan(plan, run_gate=False)
            row["executed"] = outcome.get("status")
            claim = await planner.verify_goal(goal, outcome)
            row["model_claimed_success"] = bool(claim.get("verified"))
        else:
            row["error"] = plan.get("error")
    except Exception as exc:  # one bad task must not stop the run
        row["error"] = f"{type(exc).__name__}: {exc}"
    row["seconds"] = round(time.monotonic() - started, 1)
    row["passed"], row["detail"] = task.check(workdir)
    return row


def _summarise(rows: List[Dict[str, Any]], agent: str) -> Dict[str, Any]:
    def rate(subset):
        return round(sum(r["passed"] for r in subset) / len(subset), 3) if subset else None

    claimed = [r for r in rows if r["model_claimed_success"] is not None]
    return {
        "when": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "agent": agent,
        "score": rate(rows),
        "passed": sum(r["passed"] for r in rows),
        "total": len(rows),
        "score_blind": rate([r for r in rows if r["kind"] == "blind"]),
        "score_needs_reading": rate([r for r in rows if r["kind"] == "needs_reading"]),
        # times the model said it had succeeded when the check says it had not
        "false_claims": sum(1 for r in claimed if r["model_claimed_success"] and not r["passed"]),
        "missed_successes": sum(
            1 for r in claimed if not r["model_claimed_success"] and r["passed"]
        ),
        "results": rows,
    }


async def run_scoreboard(
    agent: str = "beta_worker",
    tasks: Optional[List[Task]] = None,
    results_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    rows = [await _run_task(task, agent) for task in (tasks or TASKS)]
    report = _summarise(rows, agent)
    out = Path(results_dir or RESULTS)
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2)
    stamp = report["when"].replace(":", "").replace("+0000", "Z")
    (out / f"{stamp}.json").write_text(text, encoding="utf-8")
    (out / "latest.json").write_text(text, encoding="utf-8")
    return report


def _print(report: Dict[str, Any]) -> None:
    for r in report["results"]:
        claim = {True: "claimed done", False: "claimed failed", None: "no claim"}[
            r["model_claimed_success"]
        ]
        mark = "PASS" if r["passed"] else "FAIL"
        note = "" if r["passed"] else f"  ({r['error'] or r['detail']})"[:110]
        print(f"{mark}  {r['id']:<14} {r['kind']:<14} {r['seconds']:>6}s  {claim}{note}")
    print(
        f"\nScore {report['passed']}/{report['total']}"
        f"  blind {report['score_blind']}  needs reading {report['score_needs_reading']}"
        f"  false claims {report['false_claims']}"
    )


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    parser = argparse.ArgumentParser(description="Score the agent on a fixed set of tasks")
    parser.add_argument("--agent", default="beta_worker")
    parser.add_argument("--only", help="comma-separated task ids")
    args = parser.parse_args()
    wanted = set(args.only.split(",")) if args.only else None
    tasks = [t for t in TASKS if not wanted or t.id in wanted]
    _print(asyncio.run(run_scoreboard(agent=args.agent, tasks=tasks)))


if __name__ == "__main__":
    main()
