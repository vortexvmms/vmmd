"""Read-only, date-specific VCMS manpower status. No write or WhatsApp client."""
from __future__ import annotations

import hashlib
import json
import logging
import unicodedata
from collections import defaultdict
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from ...db import require_service, service_headers, shared_client
from ...settings import REST
from .router import integration_key_auth

logger = logging.getLogger("uvicorn.error")
SINGAPORE = ZoneInfo("Asia/Singapore")
DAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


class Site(BaseModel):
    id: str
    site_code: str = Field(min_length=1)
    site_name: str = Field(min_length=1)
    status: Literal["active", "archived"]
    removed: bool

    def label(self) -> dict:
        return {"site_code": self.site_code, "site_name": self.site_name}


class Worker(BaseModel):
    id: str
    worker_code: str = Field(min_length=1)
    worker_name: str = Field(min_length=1)
    status: Literal["active", "on_leave", "inactive"]

    def label(self) -> dict:
        return {"worker_code": self.worker_code, "worker_name": self.worker_name}


class Assignment(BaseModel):
    worker_id: str
    site_id: str


class Snapshot(BaseModel):
    work_date: date
    generated_at: AwareDatetime
    sites: list[Site]
    workers: list[Worker]
    allocations: list[Assignment]
    requests: list[Assignment]
    off_site_ids: list[str]


def _collation_key(value: str) -> tuple[str, str, str, str]:
    # The UI uses localeCompare for roster codes and home-leave names.
    folded = unicodedata.normalize("NFD", value.casefold())
    plain = "".join(c for c in folded if not unicodedata.combining(c))
    # English collation groups common punctuation ahead of letters/digits.
    punctuation = str.maketrans({"_": "\x01", "-": "\x02"})
    return plain.translate(punctuation), folded, value.swapcase(), value


def _full_distribution(
    work_date: date,
    sites: list[Site],
    workers_by_site: dict[str, list[Worker]],
    off: set[str],
    leave: list[Worker],
) -> str:
    """Match Allocation → All sites → Full worker list (saved records only)."""
    day = DAYS[work_date.weekday()]
    month = MONTHS[work_date.month - 1]
    lines = ["*MANPOWER DISTRIBUTION*", f"*{day}, {work_date.day:02d} {month} {work_date.year:04d}*"]
    total = 0
    for s in sites:
        rows = workers_by_site.get(s.id, [])
        total += len(rows)
        lines.extend(("", f"*{s.site_name.upper()} — {len(rows)} PAX*"))
        if s.id in off:
            lines.append("SITE NOT WORKING")
        lines.extend(f"{i}. {w.worker_code}_{w.worker_name.upper()}" for i, w in enumerate(rows, 1))
    lines.extend(("", f"*TOTAL ALLOCATED: {total} PAX*"))
    if leave:
        lines.extend(("", f"*HOME LEAVE (CURRENT STATUS): {len(leave)} PAX*"))
        lines.extend(f"{i}. {w.worker_code}_{w.worker_name.upper()}" for i, w in enumerate(leave, 1))
    return "\n".join(lines)


def summarize_snapshot(snapshot: Snapshot) -> dict:
    sites = {s.id: s for s in snapshot.sites}
    workers = {w.id: w for w in snapshot.workers}
    assigned = {a.worker_id: a.site_id for a in snapshot.allocations}
    off = set(snapshot.off_site_ids)
    if (len(sites) != len(snapshot.sites) or len(workers) != len(snapshot.workers)
            or len(assigned) != len(snapshot.allocations)):
        raise ValueError("Ambiguous manpower snapshot")
    refs = set(assigned.values()) | {r.site_id for r in snapshot.requests} | off
    if refs - sites.keys() or (set(assigned) | {r.worker_id for r in snapshot.requests}) - workers.keys():
        raise ValueError("Orphaned manpower snapshot")
    singapore_time = snapshot.generated_at.astimezone(SINGAPORE)
    historical = snapshot.work_date < singapore_time.date()
    visible = [
        s for s in snapshot.sites
        if not s.removed and (s.status == "active" or (historical and s.id in refs))
    ]
    operational = {s.id for s in visible}
    active = sorted(
        (w for w in snapshot.workers if w.status == "active"),
        key=lambda w: _collation_key(w.worker_code),
    )
    req_by_worker: dict[str, set[str]] = defaultdict(set)
    req_by_site: dict[str, set[str]] = defaultdict(set)
    for r in snapshot.requests:
        req_by_worker[r.worker_id].add(r.site_id)
        req_by_site[r.site_id].add(r.worker_id)

    by_site: dict[str, list[Worker]] = defaultdict(list)
    for worker_id, site_id in assigned.items():
        by_site[site_id].append(workers[worker_id])
    for entries in by_site.values():
        entries.sort(key=lambda w: _collation_key(w.worker_code))

    pending = [s.label() for s in visible if s.id not in off and not req_by_site.get(s.id)]
    not_working = [s.label() for s in visible if s.id in off]
    site_rows = [
        {
            **s.label(),
            "request_status": "not_working" if s.id in off else "requested" if req_by_site.get(s.id) else "pending",
            "requested_workers": len(req_by_site.get(s.id, ())),
            "allocated_workers": len(by_site.get(s.id, ())),
            "unmet_requests": sum(assigned.get(w) != s.id for w in req_by_site.get(s.id, ())),
        }
        for s in visible
    ]

    active_unallocated = [
        {**w.label(), "requested_sites": [sites[s].label() for s in sorted(req_by_worker.get(w.id, ()))]}
        for w in active if w.id not in assigned
    ]

    def match_summary(worker_id: str) -> dict:
        chosen = assigned.get(worker_id)
        return {
            **workers[worker_id].label(),
            "assigned_site": sites[chosen].label() if chosen is not None else None,
        }

    unmet = []
    conflicts = []
    for worker_id, site_ids in sorted(req_by_worker.items(), key=lambda entry: _collation_key(workers[entry[0]].worker_code)):
        if len(site_ids) > 1:
            conflicts.append({
                **match_summary(worker_id),
                "requested_sites": [sites[s].label() for s in sorted(site_ids)],
                # The DB has no supervisor acknowledgment field; do not infer approval.
                "requires_confirmation": True,
            })
        unmet.extend(
            {**match_summary(worker_id), "requested_site": sites[s].label()}
            for s in sorted(site_ids) if assigned.get(worker_id) != s
        )

    assignment_exceptions = [
        {
            **match_summary(worker_id),
            "reason": (
                "non_operational_site" if site_id not in operational
                else "site_not_working" if site_id in off
                else "worker_not_active"
            ),
        }
        for worker_id, site_id in sorted(assigned.items())
        if site_id not in operational or site_id in off or workers[worker_id].status != "active"
    ]
    blockers = [
        code for code, exists in (
            ("no_saved_allocations", not assigned),
            ("pending_site_requests", pending),
            ("unmet_requests", unmet),
            ("multi_site_requests_require_confirmation", conflicts),
            ("assignment_exceptions", assignment_exceptions),
        ) if exists
    ]
    leave = sorted(
        (w for w in snapshot.workers if w.status == "on_leave" and w.id not in assigned),
        key=lambda w: _collation_key(w.worker_name),
    )
    result = {
        "work_date": snapshot.work_date.isoformat(),
        "timezone": "Asia/Singapore",
        "counts": {
            "active_workers": len(active),
            "allocated_workers": len(assigned),
            "active_unallocated_workers": len(active_unallocated),
            "pending_sites": len(pending),
            "not_working_sites": len(not_working),
            "unmet_requests": len(unmet),
            "multi_site_conflicts": len(conflicts),
        },
        "sites": site_rows,
        "pending_sites": pending,
        "not_working_sites": not_working,
        "active_unallocated_workers": active_unallocated,
        "unmet_requests": unmet,
        "multi_site_conflicts": conflicts,
        "assignment_exceptions": assignment_exceptions,
        "distribution": {
            "ready": not blockers,
            "blockers": blockers,
            "message": None if blockers else _full_distribution(snapshot.work_date, visible, by_site, off, leave),
        },
    }
    fingerprint = hashlib.sha256(
        json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    return {**result, "snapshot_version": fingerprint, "generated_at": singapore_time.isoformat()}


def build_manpower_integration_router() -> APIRouter:
    authenticate = integration_key_auth(
        "VCMS_MANPOWER_INTEGRATION_KEY_HASHES", "VCMS_MANPOWER_INTEGRATION_EXPIRES_AT"
    )
    router = APIRouter(
        prefix="/api/integration/v1",
        tags=["integration"],
        dependencies=[Depends(authenticate)],
    )

    @router.get("/manpower-status")
    async def manpower_status(response: Response, date_param: str = Query(
        alias="date", min_length=10, max_length=10, pattern=r"^\d{4}-\d{2}-\d{2}$"
    )):
        try:
            work_date = date.fromisoformat(date_param)
        except ValueError:
            raise HTTPException(422, "Use a valid Singapore date in YYYY-MM-DD format") from None

        require_service()
        try:
            async with shared_client() as client:
                result = await client.post(
                    f"{REST}/rpc/integration_manpower_status_v1",
                    headers=service_headers(),
                    json={"p_work_date": work_date.isoformat()},
                    timeout=15,
                )
            if result.status_code != 200:
                raise ValueError("Manpower snapshot unavailable")
            snapshot = Snapshot.model_validate(result.json())
            if snapshot.work_date != work_date:
                raise ValueError("Manpower snapshot date mismatch")
            data = summarize_snapshot(snapshot)
        except (httpx.HTTPError, ValueError, ValidationError):
            logger.warning("integration_manpower_read failed date=%s", work_date)
            raise HTTPException(503, "Manpower status unavailable") from None

        response.headers["Cache-Control"] = "no-store"
        logger.info(
            "integration_manpower_read date=%s sites=%d allocated=%d ready=%s",
            work_date, len(data["sites"]), data["counts"]["allocated_workers"], data["distribution"]["ready"],
        )
        return data

    return router
