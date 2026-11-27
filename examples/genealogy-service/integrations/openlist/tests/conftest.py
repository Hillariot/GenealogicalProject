import asyncio
import selectors
import socket
import time

import pytest


class TimerSelector(selectors.SelectSelector):
    def select(self, timeout=None):
        if self.get_map():
            raise AssertionError("Offline tests must not register socket I/O")
        if timeout:
            time.sleep(timeout)
        return []


class OfflineLoop(asyncio.SelectorEventLoop):
    # MockTransport needs timers/tasks, not sockets. Windows socketpair would
    # otherwise open a TCP loopback connection, blocked by this environment.
    def _make_self_pipe(self):
        self._ssock = self._csock = None

    def _close_self_pipe(self):
        pass


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Open List tests must not use the network")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    loop = OfflineLoop(selector=TimerSelector())
    try:
        yield loop
    finally:
        loop.close()
