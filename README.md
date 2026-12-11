# PatchProof

PatchProof is a Python prototype for turning a GitHub issue into a reviewed pull request. The intended workflow starts with a proposed fix, waits for human approval, then edits the checkout and runs tests.

## Working today

- `main.py` fetches an issue by number or lists open issues from `ShubhamCodeWiz/blog_fastapi`.
- `spec_agent.py` and `executor_agent.py` are independent Groq-backed prototypes. The spec agent reads the checkout configured by `TARGET_REPO` and prints the validated `SpecPlan` as JSON. The executor prints code for the supplied task.
- `tools.py` provides three standalone functions for a local checkout. `list_files` lists eligible paths, `read_file` reads UTF-8 text, and `search_code` finds matching lines. They share repository-boundary, ignore-file, and sensitive-filename checks. Configurable resource budgets and worker deadlines bound each call; results include completeness and skipped-file metadata.

## Run locally

Use Python 3.12+, uv, and Git. From the project root:

```sh
uv sync --locked
uv run python main.py
uv run pytest -v
```

The read-tool tests run locally without an API key. To try either agent, set `GROQ_API_KEY` in your environment or local `.env`, then run `uv run python spec_agent.py` or `uv run python executor_agent.py`. To see which tests detect a disabled safeguard, run `uv run python scripts/verify_security_tests.py`.

## Inspect a Spec Agent run in Logfire

From the project root, run `uv run logfire auth` and `uv run logfire init` to sign in and select the destination project. For an EU project, pass `--region eu` to both commands. The CLI keeps project credentials in the ignored `.logfire/` directory. With a project connected, running `uv run python spec_agent.py` sends issue text, model messages, tool arguments, file text, paths, and matching repository lines to that project.

For a small trace, enter “Plan a docstring for add. Search once for the literal `def add(`, then use that match to identify the file and line.” Open the run in the project's Live view and expand its spans in time order.

1. Select the first model request. Under attributes, inspect `gen_ai.system_instructions`, `gen_ai.input.messages`, and `gen_ai.output.messages`. The output contains the requested tool, arguments, and call ID.
2. Select the `search_repository` tool span. Inspect `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result` for the query and matches.
3. Select the next model request. In `gen_ai.input.messages`, find the tool response with the same call ID. Compare `gen_ai.usage.input_tokens` on these two model spans. The second input includes both the earlier tool call and its result. Each span also shows its elapsed duration and, when Groq reports it, `gen_ai.usage.output_tokens`.

For a failed call, inspect its exception events and any `pydantic_ai.tool.retry.*` or `pydantic_ai.output.retry.*` attributes, then check the next request for retry feedback. The trace shows the SDK's conversation representation. Hidden reasoning is unavailable, and a rejected request without provider-reported usage has no reliable token count.

## Planned work

1. Clone the target repository and create a working branch.
2. Connect issue intake, spec approval, and task-by-task edits. Verify changes in Docker, retry failed checks, and open a pull request for human review.

See the [read-tool design and limitations](docs/03-repository-read-tools.md) and the [project architecture and longer-term roadmap](docs/02-patchproof-architecture-and-adrs.md).
