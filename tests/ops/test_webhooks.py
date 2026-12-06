from ops.harness import HEADERS, assert_same_html, legacy_request
from ops.test_activity import check_post

DELIVERIES = [
    {"id": 1, "delivered_at": "2026-12-06T11:59:30Z", "event": "repository", "action": "created", "subject": "ITlusions/ITL.Docs",
     "status_code": 201, "status": "Created", "response": "created CIIntegration forgejo/itl-docs-ci"},
    {"id": 2, "delivered_at": "2026-12-06T11:00:00Z", "event": "repository", "action": "created", "subject": "ITlusions/ITL.Docs",
     "status_code": 200, "response": "ci integration already exists, skipping"},
    {"id": 3, "delivered_at": "2026-12-05T11:00:00Z", "event": "push", "action": "", "subject": "", "status_code": 200,
     "response": "ignored: event push"},
    {"id": 4, "delivered_at": "2026-12-06T09:00:00Z", "event": "repository", "action": "created", "subject": "ITlusions/fork",
     "status_code": 200, "response": "ignored: fork"},
    {"id": 5, "delivered_at": "2026-12-06T08:00:00Z", "event": "repository", "action": "created", "subject": "x/y",
     "status_code": 200, "response": "ignored: archived"},
    {"id": 6, "delivered_at": "2026-12-06T07:00:00Z", "event": "repository", "action": "edited", "subject": "x/y",
     "status_code": 200, "response": "ignored: action edited"},
    {"id": 7, "delivered_at": "2026-12-06T06:00:00Z", "event": "repository", "action": "created", "subject": "evil/y",
     "status_code": 200, "response": "ignored: owner evil"},
    {"id": 8, "delivered_at": "2026-12-06T05:00:00Z", "event": "ping", "action": "", "subject": "", "status_code": 401,
     "status": "Unauthorized", "response": "invalid signature"},
    {"id": 9, "delivered_at": "2026-12-06T04:00:00Z", "event": "ping", "action": "", "subject": "", "status_code": 503,
     "response": "not configured"},
    {"id": 10, "delivered_at": "2026-12-06T03:00:00Z", "event": "repository", "action": "created", "subject": "a/b",
     "status_code": 500, "status": "Internal Server Error", "response": "boom <x>", "redelivery": True},
    {"id": 11, "delivered_at": "2026-12-06T02:00:00Z", "event": "ping", "action": "", "subject": "", "status_code": 0,
     "response": ""},
    {"id": 12, "delivered_at": "2026-12-06T01:00:00Z", "event": "ping", "action": "", "subject": "", "status_code": 204,
     "response": "fine"},
]


def get(worlds, client, **data):
    old, _new = worlds(**data)
    status, text, _c, _ = legacy_request(old, "GET", "/manage/webhooks")
    response = client.get("/manage/webhooks", headers=HEADERS)
    assert status == response.status_code == 200
    assert_same_html(text, response.get_data(as_text=True))


def test_webhooks_all_result_kinds(worlds, client):
    get(worlds, client, deliveries=DELIVERIES, credentials={"slug": "itl-ci-onboarding"})


def test_webhooks_empty_and_unavailable(worlds, client):
    get(worlds, client, deliveries=[])
    get(worlds, client, deliveries=None)
    get(worlds, client, deliveries=None, credentials={"slug": "  itl-ci-onboarding "})


def test_redeliver_ok(worlds, client):
    calls = check_post(worlds, client, "/manage/webhooks/redeliver", "id=10", deliveries=DELIVERIES)
    assert calls[0] == ("redeliver", "10")
    assert calls[1][2] == "Redelivered webhook"


def test_redeliver_failure_renders_flash(worlds, client):
    check_post(worlds, client, "/manage/webhooks/redeliver", "id=10", deliveries=DELIVERIES, redeliver_error="GitHub said no")
    check_post(worlds, client, "/manage/webhooks/redeliver", "", deliveries=DELIVERIES, redeliver_error="empty id")
