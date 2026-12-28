# Autonomous Agent Council

Three agents (Autobot, Alpha and Beta) that take goals, plan, act through tools, and
propose changes to their own code. Every change is tested before it is offered, and
you stay in control through Telegram and pull requests.

This is an experiment. The loop and its safety controls are tested; how well the agents
decide with a real model is not yet measured. Use the scoreboard below to measure it.

## How it works

1. A goal arrives from you, from a GitHub issue, or from the agents themselves.
2. The agent works one step at a time. It picks a tool and its exact input, sees the
   result, then chooses the next step. A failed step is shown to it so it can correct.
3. Editor steps read and change files; shell steps run in Docker.
4. If files changed, a test gate runs. A failing gate reverts those files.
5. A second model call checks whether the goal was really met.

Self-change follows the same shape. An agent proposes a change, all three agents must
approve it, it is applied on its own branch, the test gate runs there, and only then is
the branch pushed and opened as a pull request for you to merge.

A proposal can add files or make small edits to existing ones. The agent may ask to
read up to three files first, then send patches that must each match exactly one place. New
Python files must arrive with a test, and the gate runs that test. Proposals are no
longer filtered by keyword scores.

## Quick start

Python 3.10 to 3.13.

```
pip install -r requirements.txt
cp .env.example .env
```

In `.env` set:

- `HMAC_SECRET_KEY` to a long random value.
- One model key, for example `GROQ_API_KEY` or `OPENROUTER_API_KEY`. Models and their
  order of preference are listed in `providers.yaml`.

For better results set `ZAI_API_KEY` and `OPENAI_API_KEY`. Both are paid. GLM-5.3 is
marked `strong` and does the planning, editing and checking; GPT-6 Luna is marked `fast`
and does the routine calls. Any provider can be given a tier in `providers.yaml`.

Then:

```
python -m pytest -q                  # the test suite
python main.py --preflight           # can it reach a model?
python main.py --task "Create a file called hello.txt containing the word hello"
python council_daemon.py --test      # three cycles, then stop
python council_daemon.py             # run continuously
```

## Measure it: the scoreboard

```
python -m scoreboard.run
```

Ten small tasks, each with a check that does not depend on the model's opinion of its
own work. The report gives a score, a split between tasks that can be planned blind and
tasks that need the agent to use what it reads, and the number of times the model
claimed success when the check failed. Results are saved in `scoreboard/results/`.

Run it before and after any change to prompts, models or the loop. A change that does
not move the score has not been shown to help.

`python -m scoreboard.run --mode upfront` scores the older plan-everything-first loop,
so you can see what working step by step is worth with your model.

## Switches

All are off unless set in `.env`.

| Setting | Effect |
| --- | --- |
| `COUNCIL_ALLOW_GIT_WRITES=1` | Agents may create branches, push them and open pull requests. Needs the `gh` CLI, signed in. |
| `COUNCIL_PUSH_TO_MAIN=1` | Agents may also merge and push straight to `main`. Leave off unless you accept unreviewed changes. |
| `COUNCIL_PLAN_MODE=upfront` | Plan every step before acting, as before. The default is step by step. |
| `COUNCIL_REQUIRE_TESTS=0` | Allow proposals that add Python files without a test. |
| `COUNCIL_SCOREBOARD_GATE=1` | A self-change must not lower the scoreboard score. Runs the scoreboard for every change, so it costs model calls. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Operator channel: status, approvals and stop. |
| `SANDBOX_MODE=developer-unsafe` | Run shell steps without Docker. For local debugging only. |

`python council_daemon.py --autonomy safe|limited|full` sets how much the agents may
change without you. At `limited`, the default, they implement low-risk changes alone
and wait for your `/approve` on the rest.

## Operator commands (Telegram)

`/status`, `/goal <text>`, `/approve <id>`, `/reject <id> <reason>`, `/who`, `/help`,
and `/stop`, which halts all self-change and git writes until the daemon restarts.

## Safety notes

- Run the daemon in its own clone, not the one you edit in.
- Nothing resets or stashes the working tree. A failed change reverts only the files
  it wrote.
- Agents cannot propose changes to git-ignored paths or to the files on the deny list
  in `core/mutation_safety_gate.py`.
- Changes to the critical files listed there wait for your `/approve`, whatever the
  autonomy level.
- `secrets.vault` is encrypted but committed. Keep the master key long and random, and
  rotate the keys inside it if the repository is public.

## Layout

| Path | What it holds |
| --- | --- |
| `council_daemon.py`, `main.py` | Entry points |
| `core/agent_loop.py` | The cycle each agent runs |
| `core/planning.py` | Plan, execute, test gate, verify |
| `core/evolution.py` | Proposals, voting, applying and promoting self-change |
| `core/git_guard.py` | The switches above and the stop control |
| `governance/` | Voting, audit log, signing |
| `tools/` | Tools agents can call, found at start-up |
| `scoreboard/` | Tasks and runner |
| `tests/` | Test suite, also run by GitHub on every pull request |

## Known limits

- How well the agents decide with a real model is unmeasured until you run the
  scoreboard.
- Working step by step costs one model call per step, up to ten steps a goal.
- When proposing a change an agent can read up to three files first, in one round.
- Run data (`trajectories/`, `agent_configs/`, `versions/` and similar) is no longer
  kept in git. It stays on the machine that produced it.

The previous README is kept at `docs/README_2026-07.md`.
