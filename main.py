import asyncio

import httpx


def print_issue(issue):
    print(f"Number: {issue['number']}")
    print(f"Title: {issue['title']}")
    print(f"Body: {issue['body']}")
    print(f"State: {issue['state']}")


async def main():
    choice = input("Enter an issue number or 'all': ").strip()
    url = "https://api.github.com/repos/ShubhamCodeWiz/blog_fastapi/issues"

    async with httpx.AsyncClient() as client:
        if choice.lower() != "all":
            response = await client.get(f"{url}/{choice}")
            response.raise_for_status()
            print_issue(response.json())
        else:
            params = {"state": "open", "per_page": 100}
            while url:
                response = await client.get(url, params=params)
                response.raise_for_status()
                for issue in response.json():
                    if "pull_request" not in issue:
                        print_issue(issue)
                        print()
                url = response.links.get("next", {}).get("url")
                params = None


if __name__ == "__main__":
    asyncio.run(main())
