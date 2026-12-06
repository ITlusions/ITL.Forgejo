import pytest

from base.services import kube
from services.fakes import FakeKube


@pytest.fixture
def fake_kube(monkeypatch):
    fake = FakeKube()
    monkeypatch.setattr(kube, "get_kube", lambda: fake)
    return fake
