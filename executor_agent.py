from pathlib import Path

from dotenv import load_dotenv
from pydantic_ai import Agent


load_dotenv()

agent = Agent(
    "groq:openai/gpt-oss-120b",
    instructions=Path(__file__).with_name("executor_agent_instructions.md").read_text(encoding="utf-8"),
)

if __name__ == "__main__":
    user_input = input("Enter your task: ")
    result = agent.run_sync(user_input)
    print(result.output)
