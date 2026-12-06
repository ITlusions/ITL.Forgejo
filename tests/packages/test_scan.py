"""POST /manage/packages/scan: forced scan, audit entry and the redirect back to the catalog."""

from .support import EMAIL, HEADERS


def test_scan_redirects_with_303(monkeypatch, client):
    import base.services.packages as svc
    import base.views.packages as views
    forced, audited = [], []
    monkeypatch.setattr(svc, "ensure_package_scan", lambda force=False: forced.append(force))
    monkeypatch.setattr(views, "append_audit", lambda *a: audited.append(a))

    response = client.post("/manage/packages/scan", headers=HEADERS)
    assert response.status_code == 303
    assert response.headers["Location"] == "/manage/packages"
    assert forced == [True]
    assert audited == [(EMAIL, "Started package scan", "")]


def test_scan_requires_identity(monkeypatch, client):
    import base.services.packages as svc
    called = []
    monkeypatch.setattr(svc, "ensure_package_scan", lambda force=False: called.append(force))
    assert client.post("/manage/packages/scan").status_code == 403
    assert called == []


def test_scan_rejects_get(client):
    # method not allowed is reported as a plain 404 on purpose
    assert client.get("/manage/packages/scan", headers=HEADERS).status_code == 404
