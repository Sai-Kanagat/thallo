import socket

import pytest

from tests.wp18_measure.conftest import mem, verifier  # noqa: F401
from tests.wp24_api.conftest import pg_urls, w, world  # noqa: F401


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Nothing here dials out. (Not wp18's version: it also blocks socket(), which the test client needs.)"""
    def boom(*a, **k):
        raise AssertionError("outside call attempted")
    monkeypatch.setattr(socket, "create_connection", boom)
