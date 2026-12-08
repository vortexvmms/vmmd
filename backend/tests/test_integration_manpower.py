import asyncio
import hashlib
import json
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.modules.integration import manpower
from app.modules.integration.router import build_integration_router

KEY = "fixture-manpower-key-not-real"
ATTENDANCE_KEY = "fixture-attendance-key-not-real"
DATE = "2026-12-09"


def site(key, code, name=None, status="active", removed=False):
    return dict(id=key, site_code=code, site_name=name or code, status=status, removed=removed)


def worker(key, code, name, status="active"):
    return dict(id=key, worker_code=code, worker_name=name, status=status)


def placement(worker_id, site_id):
    return dict(worker_id=worker_id, site_id=site_id)


def sample():
    return {
        "work_date": DATE,
        "generated_at": "2026-12-08T16:01:00+00:00",
        "sites": [
            site("a", "CAG-T2"), site("b", "PCS-M&P"),
            site("c", "TWRP"), site("x", "OLD", status="archived"),
        ],
        "workers": [
            worker("2", "VEW020", "Worker Two"),
            worker("1", "VEW002", "Worker One",),
            worker("3", "EMP-101", "Worker Three"),
            worker("4", "VEW004", "Worker Four"),
            worker("5", "VEW005", "Worker Five", "inactive"),
            worker("6", "VEW006", "Worker Six", "on_leave"),
        ],
        "allocations": [placement("2", "b"), placement("3", "a"), placement("1", "b")],
        "requests": [placement("2", "b"), placement("3", "a")],
        "off_site_ids": ["c"],
    }


@pytest.fixture
def api(monkeypatch):
    for prefix, key in (
        ("VCMS_MANPOWER_INTEGRATION", KEY), ("VCMS_INTEGRATION", ATTENDANCE_KEY)
    ):
        monkeypatch.setenv(prefix + "_KEY_HASHES", hashlib.sha256(key.encode()).hexdigest())
        monkeypatch.setenv(prefix + "_EXPIRES_AT", "2099-01-01T00:00:00Z")

    app = FastAPI()
    app.include_router(build_integration_router())
    app.include_router(manpower.build_manpower_integration_router())
    payload = sample()
    mode = {"db_status": 200}
    calls = []

    def db(req):
        assert req.method == "POST"
        assert req.url.path == "/rest/v1/rpc/integration_manpower_status_v1"
        calls.append(json.loads(req.content))
        return httpx.Response(mode["db_status"], json=payload)

    @asynccontextmanager
    async def client():
        async with httpx.AsyncClient(transport=httpx.MockTransport(db)) as c:
            yield c

    monkeypatch.setattr(manpower, "shared_client", client)
    monkeypatch.setattr(manpower, "require_service", lambda: None)
    monkeypatch.setattr(manpower, "REST", "https://example.test/rest/v1")

    def request(path="/manpower-status?date=" + DATE, key=KEY, method="GET"):
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as c:
                headers = {"Authorization": "Bearer " + key} if key else {}
                return await c.request(method, "/api/integration/v1" + path, headers=headers)
        return asyncio.run(run())

    return request, calls, payload, mode


@pytest.mark.parametrize("key", ["", "incorrect", ATTENDANCE_KEY])
def test_manpower_rejects_missing_wrong_and_attendance_key(api, key):
    get, calls, _, _ = api
    assert get(key=key).status_code == 401
    assert not calls


@pytest.mark.parametrize("setting,value", [
    ("VCMS_MANPOWER_INTEGRATION_KEY_HASHES", ""),
    ("VCMS_MANPOWER_INTEGRATION_EXPIRES_AT", "2001-01-01T00:00:00Z"),
    ("VCMS_MANPOWER_INTEGRATION_EXPIRES_AT", "2099-01-01"),
])
def test_manpower_fail_closed(api, monkeypatch, setting, value):
    get, calls, _, _ = api
    monkeypatch.setenv(setting, value)
    assert get().status_code == 503
    assert not calls


def test_manpower_key_does_not_grant_attendance_and_no_mutating_routes(api):
    get, calls, _, _ = api
    assert get("/attendance?from=2026-12-09&to=2026-12-09").status_code == 401
    assert get(method="POST").status_code == 405
    assert get(method="PATCH").status_code == 405
    assert not calls


@pytest.mark.parametrize("query", ["", "?date=2026-02-30", "?date=20261209", "?date=1796774400"])
def test_date_required_and_strict(api, query):
    get, calls, _, _ = api
    assert get("/manpower-status" + query).status_code == 422
    assert not calls


def test_complete_snapshot_one_read_and_no_sensitive_fields(api):
    get, calls, snapshot, _ = api
    snapshot["workers"][0].update(fin="NOT-EXPOSED", phone="NOT-EXPOSED")
    snapshot["requests"][0]["note"] = "NOT-EXPOSED"
    r = get()
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert calls == [{"p_work_date": DATE}]
    a = r.json()
    assert a["work_date"] == DATE and a["timezone"] == "Asia/Singapore"
    assert a["generated_at"] == "2026-12-09T00:01:00+08:00"
    assert "NOT-EXPOSED" not in r.text
    assert a["counts"] == {
        "active_workers": 4, "allocated_workers": 3, "active_unallocated_workers": 1,
        "pending_sites": 0, "not_working_sites": 1, "unmet_requests": 0, "multi_site_conflicts": 0,
    }
    assert a["active_unallocated_workers"] == [
        {"worker_code": "VEW004", "worker_name": "Worker Four", "requested_sites": []}
    ]
    assert a["not_working_sites"] == [{"site_code": "TWRP", "site_name": "TWRP"}]
    assert a["distribution"]["ready"]
    assert "*TOTAL ALLOCATED: 3 PAX*" in a["distribution"]["message"]
    assert "Worker Five".upper() not in a["distribution"]["message"]


def test_snapshot_fingerprint_is_stable_but_changes_with_assignments(api):
    get, _, snapshot, _ = api
    first = get().json()["snapshot_version"]
    snapshot["generated_at"] = "2026-12-08T16:02:00+00:00"
    snapshot["requests"].reverse()
    snapshot["allocations"].reverse()
    assert get().json()["snapshot_version"] == first
    snapshot["allocations"].append(placement("4", "a"))
    assert get().json()["snapshot_version"] != first


def test_pending_conflicting_unmet_and_off_assignments_block_text(api):
    get, _, snapshot, _ = api
    snapshot["sites"].append(site("d", "NEW"))
    snapshot["requests"] += [placement("2", "a"), placement("4", "b"), placement("4", "b")]
    snapshot["allocations"].append(placement("5", "c"))
    a = get().json()
    assert a["distribution"]["message"] is None
    assert not a["distribution"]["ready"]
    assert set(a["distribution"]["blockers"]) == {
        "pending_site_requests", "unmet_requests",
        "multi_site_requests_require_confirmation", "assignment_exceptions",
    }
    assert a["assignment_exceptions"][0]["reason"] == "site_not_working"
    assert a["pending_sites"] == [{"site_code": "NEW", "site_name": "NEW"}]
    assert a["counts"]["unmet_requests"] == 2
    assert a["multi_site_conflicts"][0]["requires_confirmation"] is True
    assert a["multi_site_conflicts"][0]["assigned_site"]["site_code"] == "PCS-M&P"


def test_saved_assignment_to_a_removed_site_blocks_message(api):
    get, _, snapshot, _ = api
    snapshot["sites"].append(site("r", "REMOVED", removed=True))
    snapshot["allocations"].append(placement("4", "r"))
    a = get().json()
    assert a["distribution"]["message"] is None
    assert a["assignment_exceptions"][0]["reason"] == "non_operational_site"


def test_empty_result_cannot_be_mistaken_for_ready(api):
    get, _, snapshot, _ = api
    snapshot.update(sites=[], workers=[], allocations=[], requests=[], off_site_ids=[])
    a = get().json()
    assert a["distribution"] == {
        "ready": False, "blockers": ["no_saved_allocations"], "message": None,
    }


@pytest.mark.parametrize("failure", ["mismatched_date", "duplicate_assignment", "orphaned_site", "upstream_503"])
def test_bad_snapshot_returns_503_instead_of_a_partial_report(api, failure):
    get, _, snapshot, mode = api
    if failure == "mismatched_date":
        snapshot["work_date"] = "2026-12-08"
    elif failure == "duplicate_assignment":
        snapshot["allocations"].append(placement("2", "a"))
    elif failure == "orphaned_site":
        snapshot["allocations"].append(placement("4", "bad"))
    else:
        mode["db_status"] = 503
    r = get()
    assert r.status_code == 503
    assert "distribution" not in r.json()


@pytest.mark.skipif(not shutil.which("node"), reason="Node is needed for the existing browser formatter")
def test_matches_existing_browser_full_worker_list(api):
    get, _, snapshot, _ = api
    # Run the existing UI formatter as the oracle; do not change the UI file.
    path = Path(__file__).resolve().parents[2] / "frontend" / "allocation.html"
    script = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const snap = JSON.parse(fs.readFileSync(0, 'utf8'));
const source = fs.readFileSync(process.argv[1], 'utf8');
const code = source.slice(source.indexOf('    function siteStats('), source.indexOf('    function renderProductivity('))
  + source.slice(source.indexOf('    function generateAllocationPreview('), source.indexOf('    async function copyAllocationMessage('));
const lookup = Object.fromEntries(snap.workers.map(w => [w.id, w]));
const req = {};
snap.requests.forEach(r => (req[r.site_id] ??= new Set()).add(r.worker_id));
const nodes = {
  'message-site': {value:'__all__'},
  'message-format': {value:'full'},
  'date': {value:snap.work_date},
  'message-warning': {},
  'allocation-message-text': {},
};
vm.runInNewContext(code + '\ngenerateAllocationPreview();', {
  document: {getElementById: id => nodes[id]},
  SITES: snap.sites.filter(s => s.status === 'active' && !s.removed),
  SITE_OFF: new Set(snap.off_site_ids),
  REQBYSITE: req,
  WORKERS: snap.workers.map(w => ({...w,name:w.worker_name})),
  ALLOC: snap.allocations.map(a => ({...a,...lookup[a.worker_id]})),
});
process.stdout.write(nodes['allocation-message-text'].value);
"""
    expected = subprocess.run(
        ["node", "-e", script, str(path)], input=json.dumps(snapshot),
        text=True, capture_output=True, check=True,
    ).stdout
    assert get().json()["distribution"]["message"] == expected
