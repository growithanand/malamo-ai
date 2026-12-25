"""Connect to a MALAMO A2A server without sending the token anywhere else."""

from urllib.parse import urlsplit

import httpx
from a2a.client import (
    A2ACardResolver,
    AuthInterceptor,
    Client,
    ClientConfig,
    ClientFactory,
    InMemoryContextCredentialStore,
)
from a2a.client.client import ClientCallContext
from a2a.types.a2a_pb2 import AgentCard
from a2a.utils.errors import A2AError

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_PORTS = {"http": 80, "https": 443}


class UntrustedServer(Exception):
    """The server cannot be reached, or cannot be trusted with the token."""


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    host = parts.hostname or ""
    return (
        parts.scheme,
        "loopback" if host in _LOOPBACK else host,
        parts.port or _PORTS.get(parts.scheme),
    )


async def connect(
    http: httpx.AsyncClient, url: str, token: str
) -> tuple[Client, AgentCard, ClientCallContext]:
    """Read the Agent Card at ``url`` and return a client that sends the token.

    The card is public and unsigned, and the SDK sends requests to the address
    it names. A card that names another server is refused, as is an unencrypted
    connection to another machine.
    """
    scheme, host, _ = _origin(url)
    if scheme != "https" and not (scheme == "http" and host == "loopback"):
        raise UntrustedServer("Use https for a server on another machine.")
    try:
        card = await A2ACardResolver(http, url).get_agent_card()
    except A2AError as exc:
        raise UntrustedServer(f"No A2A server answered at {url}.") from exc
    named = {_origin(interface.url) for interface in card.supported_interfaces}
    if named != {_origin(url)}:
        raise UntrustedServer(
            f"The Agent Card at {url} names a different address, so the token was "
            "not sent."
        )
    credentials = InMemoryContextCredentialStore()
    await credentials.set_credentials("malamo", "bearer", token)
    client = ClientFactory(ClientConfig(httpx_client=http)).create(
        card, [AuthInterceptor(credentials)]
    )
    return client, card, ClientCallContext(state={"sessionId": "malamo"})
