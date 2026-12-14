"""Shared fixtures for MakerWorld Stats tests."""
import os
import sys

import pytest

if sys.platform == "win32" and not os.environ.get("CI"):
    # Windows asyncio creates a loopback socketpair per event loop, which
    # pytest-socket blocks; connect is still restricted to 127.0.0.1 by PHACC.
    import pytest_socket

    pytest_socket.disable_socket = lambda *args, **kwargs: None

from helpers import MockSession  # noqa: E402


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load the custom integration in every test."""
    yield


@pytest.fixture
def routes(monkeypatch):
    """Patch aiohttp.ClientSession with a URL -> MockResponse mapping."""
    import aiohttp

    registered: dict = {}
    session = MockSession(registered)
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *args, **kwargs: session)
    return registered
