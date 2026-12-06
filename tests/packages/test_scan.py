"""POST /manage/packages/scan: forced scan, audit entry and the redirect back to the catalog."""

from .support import EMAIL, HEADERS, make_legacy_handler


def test_scan_redirects_with_303_like_legacy(monkeypatch, lm, client):
    import base.services.packages as svc
    import base.views.packages as views
    forced, audited = [], []
    monkeypatch.setattr(svc, "ensure_package_scan", lambda force=False: forced.append(force))
    monkeypatch.setattr(views, "append_audit", lambda *a: audited.append(a))
    monkeypatch.setattr(lm, "ensure_package_scan", lambda force=False: forced.append(("legacy", force)))
    monkeypatch.setattr(lm, "append_audit", lambda *a: audited.append(("legacy",) + a))

    handler = make_legacy_handler(lm, "/manage/packages/scan")
    handler._handle_packages_scan()
    assert handler.redirect[0] == 303 and ("Location", "/manage/packages") in handler.redirect

    response = client.post("/manage/packages/scan", headers=HEADERS)
    assert response.status_code == 303
    assert response.headers["Location"] == "/manage/packages"
    assert forced == [("legacy", True), True]
    assert audited == [("legacy", EMAIL, "Started package scan", ""), (EMAIL, "Started package scan", "")]


def test_scan_requires_identity(monkeypatch, client):
    import base.services.packages as svc
    called = []
    monkeypatch.setattr(svc, "ensure_package_scan", lambda force=False: called.append(force))
    assert client.post("/manage/packages/scan").status_code == 403
    assert called == []


def test_scan_rejects_get(client):
    # the app maps 405 to the legacy plain 404
    assert client.get("/manage/packages/scan", headers=HEADERS).status_code == 404
