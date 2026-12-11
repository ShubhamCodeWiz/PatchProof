from pathlib import Path

import logfire
from dotenv import load_dotenv
from pydantic_ai import Agent
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.usage import UsageLimits

import tools
from structured_output import SpecPlan


load_dotenv()
logfire.configure(send_to_logfire="if-token-present")

TARGET_REPO = Path("/home/lynx/testing_patch")

REPO_LIMITS = tools.ToolLimits(max_matches=5, max_paths=20, max_output_bytes=4096)
RUN_LIMITS = UsageLimits(request_limit=4)


def search_repository(query: str) -> dict:
    """Find literal text in files. Returns matching paths, line numbers and lines."""
    return tools.search_code(query, repo_root=TARGET_REPO, limits=REPO_LIMITS)


def list_files(pattern: str) -> dict:
    """Find paths by glob. Use *app.py to include nested paths ending in app.py."""
    return tools.list_files(TARGET_REPO, pattern=pattern, limits=REPO_LIMITS)


def read_file(path: str, start_line: int | None = None, end_line: int | None = None) -> dict:
    """Read a relative path. Optionally give both inclusive line numbers, starting at 1."""
    try:
        return tools.read_file(path, TARGET_REPO, start_line=start_line, end_line=end_line, limits=REPO_LIMITS)
    except tools.ToolLimitError as exc:
        if exc.reason == "output_limit":
            return {"error": "Result too large. Request a smaller line range or search for specific text."}
        return {"error": f"Read stopped at {exc.reason}. Use the available evidence."}
    except FileNotFoundError:
        return {"error": "Path not found. Use list_files to locate it."}
    except PermissionError:
        return {"error": "Access to this path is excluded."}
    except UnicodeDecodeError:
        return {"error": "File is not readable as UTF-8."}
    except (IsADirectoryError, NotADirectoryError, ValueError):
        return {"error": "Use a relative file path and either omit both line numbers or supply 1 <= start_line <= end_line."}


agent = Agent(
    "groq:openai/gpt-oss-120b",
    tools=[read_file, search_repository, list_files],
    output_type=SpecPlan,
    instructions=Path(__file__).with_name("spec_agent_instructions.md").read_text(encoding="utf-8"),
)
logfire.instrument_pydantic_ai(agent, include_content=True)


def main():
    issue = input("enter or paste the issue in your project? ")

    try:
        result = agent.run_sync(issue, usage_limits=RUN_LIMITS)
    except UsageLimitExceeded as exc:
        raise SystemExit(f"Plan incomplete. Model request limit reached. {exc}") from None

    print(f"\nQ: {issue}\n")
    print("A:", result.output.model_dump_json(indent=2))
    print(f"\nUsage: {result.usage}")


if __name__ == "__main__":
    main()
