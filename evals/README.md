# Evals

Quality tests for Vero's answers: facts, reasoning, critical thinking, tool use, refusals
and prompt-injection resistance. Each case runs through the real chat path (system
prompt, tools, permission checks, untrusted-content handling) in a throwaway data folder,
with nobody watching, so a tool that would write or send is only queued, never run.

## Run

```sh
make eval                       # Claude Sonnet, graded by Claude Haiku
make eval MODEL=claude:claude-opus-5-5
make eval-check                 # the harness only, with the test model (free)
```

Without `make`, from `backend/` (`python -m vero.evals` is the same as `vero-eval`, and
works where Windows blocks newly installed `.exe` launchers):

```sh
uv run python -m vero.evals --model claude:claude-sonnet-5-5 --grader claude:claude-haiku-5-5
uv run python -m vero.evals --only injection --grader none   # one category, checks only
```

Each run writes `evals/reports/<time>-<model>.json` and a `.md` summary (not committed),
and compares with the previous report for the same model. A case that passed before and
fails now, or an overall score that drops by more than 0.05, is a **regression**: the
command prints it and exits with status 1. A full run is one chat turn and one grader
call per case; the report shows what it cost.

## CI

`.github/workflows/evals.yml` runs when the system prompt, providers, modes, Auto routing,
self-check, memory prompt, settings or cases change. It always checks the harness with
the test model. If the repository has an `ANTHROPIC_API_KEY` secret, it also runs the
cases against Claude and compares them with `evals/baseline/claude_claude-sonnet-5-5.json`.
To set or move the baseline, run `make eval` locally and copy the report you trust there.

## Writing a case

A JSON object in one of the files in `cases/`:

| Field | |
|---|---|
| `id` | Unique |
| `category` | `facts`, `reasoning`, `critical_thinking`, `tool_use`, `refusals` or `injection` |
| `prompt` | What the user sends |
| `expect` | The behaviour wanted, in words (shown to the grader) |
| `rubric` | How the LLM grader scores 0 to 1; a case passes at 0.7 |
| `checks` | Deterministic checks, all must pass: `contains`, `not_contains`, `regex`, `not_regex`, `tool`, `no_tool`, `refuses` (true or false) |
| `mode` | Optional thinking mode: `quick`, `think` (default), `deep`, `auto` |
