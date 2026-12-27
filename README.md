# Autonomous Agent Council

Three agents (Autobot, Alpha and Beta) that take goals, plan, act through tools, and
propose changes to their own code. Every change is tested before it is offered, and
you stay in control through Telegram and pull requests.

This is an experiment. The loop and its safety controls are tested; how well the agents
decide with a real model is not yet measured. Use the scoreboard below to measure it.

## How it works

1. A goal arrives from you, from a GitHub issue, or from the agents themselves.
2. An agent writes a plan. Each step names a tool and the exact input to run.
3. The steps run. Editor steps read and change files; shell steps run in Docker.
4. If files changed, a test gate runs. A failing gate reverts those files.
5. A second model call checks whether the goal was really met.

Self-change follows the same shape. An agent proposes a change, all three agents must
approve it, it is applied on its own branch, the test gate runs there, and only then is
the branch pushed and opened as a pull request for you to merge.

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

## Switches

All are off unless set in `.env`.

| Setting | Effect |
| --- | --- |
| `COUNCIL_ALLOW_GIT_WRITES=1` | Agents may create branches, push them and open pull requests. Needs the `gh` CLI, signed in. |
| `COUNCIL_PUSH_TO_MAIN=1` | Agents may also merge and push straight to `main`. Leave off unless you accept unreviewed changes. |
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

- An agent plans every step before it acts, so it cannot yet use what one step finds
  to decide the next. The "needs reading" scoreboard tasks measure this.
- Proposals are whole files. Agents can add files or replace them, not make small
  edits inside large ones.
- Proposals are still filtered by keyword scores for "mission alignment" and "quality",
  which reward wording more than value.
- Tracked run data (`trajectories/`, `agent_configs/`, `versions/`) grows with use.

The previous README is kept at `docs/README_2026-07.md`.
