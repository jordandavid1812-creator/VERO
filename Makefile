# Shortcuts. On Windows without make, run the same commands from backend/.
.PHONY: eval eval-check

MODEL ?= claude:claude-sonnet-5-5
GRADER ?= claude:claude-haiku-5-5

# Quality tests against the current prompt and model; exits 1 on a regression.
eval:
	cd backend && uv run vero-eval --model $(MODEL) --grader $(GRADER)

# The eval harness itself, with the test model (no API key, no cost).
eval-check:
	cd backend && uv run vero-eval --model fake:echo --grader none --reports ../evals/reports-check
