import socket

import pytest

from devbridge.project import ProjectManager


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Tests must not use the network")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


@pytest.fixture
def project(tmp_path):
    return ProjectManager.initialize(tmp_path / "project")
