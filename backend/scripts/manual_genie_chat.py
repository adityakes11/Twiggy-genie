import argparse
import getpass
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _sse_events(response: httpx.Response) -> Iterator[tuple[str, dict]]:
    event_name = "message"
    data_lines: list[str] = []
    for line in response.iter_lines():
        if line == "":
            if data_lines:
                try:
                    payload = json.loads("\n".join(data_lines))
                except json.JSONDecodeError as error:
                    raise RuntimeError(
                        f"Invalid SSE JSON payload: {error}"
                    ) from error
                yield event_name, payload
            event_name = "message"
            data_lines = []
        elif line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())


def _print_event(event: str, payload: dict) -> None:
    if event == "token":
        print(payload.get("text", ""), end="", flush=True)
    elif event == "tool_call":
        print(f"\n[tool call] {payload.get('name')}: {payload.get('arguments', {})}")
    elif event == "tool_result":
        print(f"\n[tool result] {payload.get('name')}: {payload.get('result', payload.get('error'))}")
    elif event == "preview":
        print("\n[preview]")
        print(json.dumps(payload.get("preview"), indent=2, ensure_ascii=False))
    elif event == "approval_required":
        print("\n[high-value approval required in Genie]")
    elif event == "error":
        print(f"\n[error] {payload.get('message', payload)}", file=sys.stderr)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="backslashreplace")

    parser = argparse.ArgumentParser(
        description="Interactively test Genie with the configured real LLM."
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("TWIGGY_API_URL", "http://127.0.0.1:8000"),
        help="Twiggy API base URL (default: TWIGGY_API_URL or localhost:8000)",
    )
    args = parser.parse_args()
    token = os.getenv("TWIGGY_TOKEN") or getpass.getpass("Twiggy bearer token: ")
    if not token.strip():
        parser.error("A non-empty Twiggy bearer token is required")

    headers = {"Authorization": f"Bearer {token.strip()}"}
    conversation_id: str | None = None
    approval_pending = False
    print("Genie manual chat. Type 'exit' to quit.")
    with httpx.Client(timeout=None) as client:
        while True:
            message = input("\nYou: ").strip()
            if message.casefold() in {"exit", "quit"}:
                return
            if not message:
                continue
            if message.casefold() == "approve":
                if conversation_id is None or not approval_pending:
                    print("There is no high-value approval awaiting your action.")
                    continue
                response = client.post(
                    f"{args.base_url.rstrip('/')}/api/genie/conversations/"
                    f"{conversation_id}/approve-high-value",
                    headers=headers,
                )
                if response.is_error:
                    print(f"Approval failed ({response.status_code}): {response.text}")
                else:
                    approval_pending = False
                    print(f"Order placed: {response.json()}")
                continue

            payload = {"message": message}
            if conversation_id is not None:
                payload["conversation_id"] = conversation_id
            try:
                with client.stream(
                    "POST",
                    f"{args.base_url.rstrip('/')}/api/genie/chat",
                    headers=headers,
                    json=payload,
                ) as response:
                    response.raise_for_status()
                    approval_pending = False
                    print("Genie: ", end="", flush=True)
                    for event, data in _sse_events(response):
                        if event == "session":
                            conversation_id = data.get(
                                "conversation_id",
                                conversation_id,
                            )
                        elif event == "approval_required":
                            approval_pending = True
                        _print_event(event, data)
                    print()
            except httpx.HTTPStatusError as error:
                print(
                    f"Genie request failed ({error.response.status_code}): "
                    f"{error.response.text}",
                    file=sys.stderr,
                )
            except httpx.HTTPError as error:
                print(f"Genie request failed: {error}", file=sys.stderr)


if __name__ == "__main__":
    main()
