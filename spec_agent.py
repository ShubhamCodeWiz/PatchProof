from pathlib import Path

from dotenv import load_dotenv
from pydantic_ai import Agent
from tools import search_code


load_dotenv()

TARGET_REPO = Path("/home/lynx/testing_patch")

def search_repository(query: str) -> dict:
    """Search for literal text. Pass one query string, e.g. query="def update_blog".
    Each match in the result contains path, line_number, and text."""
    return search_code(query, repo_root=TARGET_REPO)


agent = Agent(
    "groq:openai/gpt-oss-120b",
    tools = [search_repository],
    instructions=Path(__file__).with_name("spec_agent_instructions.md").read_text(encoding="utf-8"),
)


if __name__ == "__main__":
    issue = input("enter or paste the issue in your project? ")

    result = agent.run_sync(issue)

    print(f"\nQ: {issue}\n")
    print("A:", result.output)
    print(f"\nUsage: {result.usage}")

