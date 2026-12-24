"""Ask a running MALAMO A2A server one question and follow the task."""

import argparse
import asyncio
import os
import sys
from uuid import uuid4

import httpx
from a2a.client import (
    A2ACardResolver,
    AuthInterceptor,
    ClientConfig,
    ClientFactory,
    InMemoryContextCredentialStore,
)
from a2a.client.client import ClientCallContext
from a2a.helpers import get_message_text, new_text_part
from a2a.types.a2a_pb2 import Message, Role, SendMessageRequest, TaskState


async def ask(url: str, question: str, token: str) -> int:
    credentials = InMemoryContextCredentialStore()
    await credentials.set_credentials("cli", "bearer", token)
    session = ClientCallContext(state={"sessionId": "cli"})
    async with httpx.AsyncClient(timeout=120) as http:
        card = await A2ACardResolver(http, url).get_agent_card()
        print(f"{card.name} {card.version}: {card.skills[0].name}")
        client = ClientFactory(ClientConfig(httpx_client=http)).create(
            card, [AuthInterceptor(credentials)]
        )
        text, task_id = question, ""
        while True:
            state = TaskState.TASK_STATE_UNSPECIFIED
            message = Message(
                role=Role.ROLE_USER,
                message_id=uuid4().hex,
                task_id=task_id,
                parts=[new_text_part(text)],
            )
            async for event in client.send_message(
                SendMessageRequest(message=message), context=session
            ):
                if event.HasField("task"):
                    task_id = event.task.id
                elif event.HasField("status_update"):
                    status = event.status_update.status
                    state = status.state
                    name = TaskState.Name(state).removeprefix("TASK_STATE_")
                    print(f"[{name}] {get_message_text(status.message)}")
                elif event.HasField("artifact_update"):
                    print(f"\n{event.artifact_update.artifact.parts[0].text}")
            if state != TaskState.TASK_STATE_INPUT_REQUIRED:
                return 0 if state == TaskState.TASK_STATE_COMPLETED else 1
            text = input("> ")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--url", default="http://127.0.0.1:8513")
    args = parser.parse_args()
    token = os.environ.get("MALAMO_A2A_TOKEN", "").strip()
    if not token:
        parser.error("Set MALAMO_A2A_TOKEN to the server's token.")
    # Filing text can hold characters a Windows console encoding lacks.
    sys.stdout.reconfigure(encoding="utf-8")
    return asyncio.run(ask(args.url, args.question, token))


if __name__ == "__main__":
    sys.exit(main())
