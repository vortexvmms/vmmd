import asyncio
import json

import httpx
import pytest
from fastapi import HTTPException

from app import main


def user(role="admin"):
    return {"role": role, "token": "test-jwt", "user_id": "actor"}


@pytest.fixture
def db(monkeypatch):
    calls = []
    outcome = {"status": 200, "body": {"ok": True, "added": 1, "removed": 0}}

    def transport(request):
        calls.append(request)
        return httpx.Response(outcome["status"], json=outcome["body"])

    client = httpx.AsyncClient(transport=httpx.MockTransport(transport))

    class Context:
        async def __aenter__(self):
            return client

        async def __aexit__(self, *_):
            pass

    monkeypatch.setattr(main, "REST", "https://test.supabase.co/rest/v1")
    monkeypatch.setattr(main, "shared_client", Context)
    return calls, outcome


def test_bulk_uses_one_atomic_caller_authenticated_rpc(db):
    calls, _ = db
    body = main.AllocationBulk(work_date="2026-12-15", site_id="site", worker_ids=["worker"],
                               correction_reason="Missed at original submission")
    assert asyncio.run(main.save_allocation(body, user()))["added"] == 1
    assert len(calls) == 1
    assert calls[0].url.path.endswith("/rpc/save_site_allocation")
    assert calls[0].headers["Authorization"] == "Bearer test-jwt"
    assert json.loads(calls[0].content)["p_reason"] == body.correction_reason


def test_whole_day_uses_one_transactional_rpc(db):
    calls, _ = db
    body = main.AllocationDay(work_date="2026-12-15",
                              assignments={"site-one": ["worker"], "site-two": []},
                              correction_reason="Missed at original submission")
    assert asyncio.run(main.save_day_allocations(body, user()))["ok"]
    assert len(calls) == 1
    assert calls[0].url.path.endswith("/rpc/save_day_allocations")
    assert json.loads(calls[0].content)["p_assignments"] == body.assignments


def test_transfer_uses_one_atomic_caller_authenticated_rpc(db):
    calls, _ = db
    body = main.TransferBody(work_date="2026-12-15", worker_id="worker", to_site_id="site",
                             keep_other=True, correction_reason="Worked at both sites")
    asyncio.run(main.transfer_worker(body, user("site_sup")))
    assert len(calls) == 1
    assert calls[0].url.path.endswith("/rpc/add_reported_worker")
    payload = json.loads(calls[0].content)
    assert payload["p_keep_other"] is True
    assert payload["p_reason"] == body.correction_reason


@pytest.mark.parametrize("message,code,status", [
    ("Correction reason required for a submitted day", "22023", 400),
    ("Payroll month is closed. This correction is blocked.", "42501", 409),
    ("Worker already allocated to another site on this date", "23505", 409),
    ("duplicate key value", "23505", 409),
    ("Permission denied", "42501", 403),
])
def test_expected_errors_are_actionable(db, message, code, status):
    _, outcome = db
    outcome.update(status=400, body={"code": code, "message": message})
    body = main.TransferBody(work_date="2026-12-15", worker_id="worker", to_site_id="site")
    with pytest.raises(HTTPException) as error:
        asyncio.run(main.transfer_worker(body, user()))
    assert error.value.status_code == status
    assert error.value.detail


def test_unauthorised_bulk_never_reaches_database(db):
    calls, _ = db
    body = main.AllocationBulk(work_date="2026-12-15", site_id="site", worker_ids=[])
    with pytest.raises(HTTPException) as error:
        asyncio.run(main.save_allocation(body, user("payroll")))
    assert error.value.status_code == 403
    assert not calls


def test_submit_only_touches_new_workers_and_preserves_prior_submission(monkeypatch):
    writes = []
    rows = [
        {"id": "a-old", "attendance": {"id": "t-old", "present": True,
         "end_time": "18:00", "submitted_at": "2026-12-15T12:00:00Z"}},
        {"id": "a-new", "attendance": {"id": "t-new", "present": True,
         "end_time": "17:00", "submitted_at": None}},
    ]

    def transport(request):
        if request.url.path.endswith("/allocations"):
            return httpx.Response(200, json=rows)
        if request.url.path.endswith("/month_locks"):
            return httpx.Response(200, json=[])
        if request.url.path.endswith("/attendance") and request.method == "PATCH":
            writes.append(request)
            return httpx.Response(200, json=[{"id": "t-new"}])
        if request.url.path.endswith("/audit_log"):
            return httpx.Response(201, json={})
        raise AssertionError(str(request.url))

    client = httpx.AsyncClient(transport=httpx.MockTransport(transport))

    class Context:
        async def __aenter__(self):
            return client

        async def __aexit__(self, *_):
            pass

    monkeypatch.setattr(main, "REST", "https://test.supabase.co/rest/v1")
    monkeypatch.setattr(main, "shared_client", Context)
    result = asyncio.run(main.submit_day(main.SubmitDay(work_date="2026-12-15", site_id="site"), user()))
    assert result["submitted"] == 2
    assert result["newly_submitted"] == 1
    assert len(writes) == 1
    assert writes[0].url.params["id"] == "in.(t-new)"
    assert writes[0].url.params["submitted_at"] == "is.null"
    assert writes[0].headers["Authorization"] == "Bearer test-jwt"
