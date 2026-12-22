"""Minimal aiohttp stand-ins so tests do not depend on a live resolver."""


class MockResponse:
    def __init__(self, status=200, payload=None, headers=None, text=""):
        self.status = status
        self.headers = headers or {}
        self._payload = payload if payload is not None else {}
        self._text = text

    async def json(self, content_type=None):
        return self._payload

    async def text(self):
        return self._text


class MockRequest:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, *exc):
        return False


class MockSession:
    """Session and request context manager resolved from a URL mapping."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get(self, url, headers=None):
        response = self.routes.get(url)
        if isinstance(response, Exception):
            raise response
        self.requests.append(url)
        return MockRequest(response)
