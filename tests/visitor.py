"""A test client that behaves like a browser tab: it opens a guest session
before its first API request and sends the token with every request after."""

from starlette.testclient import TestClient

from malamo.sessions import SESSION_HEADER

_OPEN = ("/api/session", "/api/config")


class VisitorClient(TestClient):
    _opening = False

    def build_request(self, method, url, *args, **kwargs):
        path = str(url).split("?", 1)[0]
        if (
            not self._opening
            and SESSION_HEADER not in self.headers
            and "/api/" in path
            and not path.endswith(_OPEN)
        ):
            self.open_session()
        return super().build_request(method, url, *args, **kwargs)

    def open_session(self) -> str | None:
        self._opening = True
        try:
            response = self.post("/api/session", json={})
        finally:
            self._opening = False
        if response.status_code != 201:
            return None
        token = response.json()["token"]
        self.headers[SESSION_HEADER] = token
        return token
