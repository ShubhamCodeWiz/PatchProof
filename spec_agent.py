from dotenv import load_dotenv
from pydantic_ai import Agent


load_dotenv()

agent = Agent(
    "groq:openai/gpt-oss-120b",
    instructions="Respond to the user in fewer than 20 words.",
)

if __name__ == "__main__":
    user_input = input("Enter your message: ")
    result = agent.run_sync(user_input)
    print(result.output)
