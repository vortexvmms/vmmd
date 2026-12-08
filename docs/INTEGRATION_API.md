# Restricted attendance API v1

Initial release: GET `/api/integration/v1/attendance?from=YYYY-MM-DD&to=YYYY-MM-DD`
and GET `/api/integration/v1/worker-day?worker_code=CODE&date=YYYY-MM-DD`.
Both require `Authorization: Bearer <integration-key>`. No writes, directory,
change feed, edit history, or MCP server are provided in this release.

Configure server-only environment variables:
- `VCMS_INTEGRATION_KEY_HASHES`: one or two comma-separated lowercase SHA-256 hashes.
- `VCMS_INTEGRATION_EXPIRES_AT`: timezone-aware ISO timestamp. Required.

Missing/invalid configuration or expired access denies all reads (503). Invalid
credentials return 401. Rotation: add the new hash,
redeploy, switch caller, remove the old hash and redeploy. Environment changes
require a restart. Never commit raw keys. Both configured hashes share all-site attendance access
and expiry; use only for rotation of the same client.

Attendance supports optional `site_code` for report filtering; omission returns all
current and future sites. No site allowlist configuration is needed. Any legacy
`VCMS_INTEGRATION_SITE_CODES` setting is ignored and can be removed. Site codes
remain in every attendance record. Existing pre-change cursors must be discarded
and the date-range retrieval restarted.
Dates are inclusive Singapore work dates, maximum 62 days. `limit` defaults to 200,
valid 1–500 (outside bounds returns 422). Invalid typed parameters return 422;
malformed cursors/ranges return 400. Follow `next_cursor` without changing filters.
Pagination orders by work date and allocation UUID; each record is one allocation.
Live edits during pagination may change results: periodically re-fetch the entire
comparison period, replacing that period's local snapshot only after every page
succeeds. This also reconciles hard deletions. No incremental-delivery guarantee.
Do not infer absence from null times or missing scans. `end_next_day` preserves
night-shift semantics. Names/codes are source values, not inferred identities.

Responses contain records, next_cursor, has_more, server_time; timestamps use ISO
8601 offsets. Fields are explicitly restricted; no FIN, photos, documents or notes.
Read logs contain endpoint, date range, row count and duration, never credentials
or full records. Configure durable retention externally if required; this initial
release does not promise database audit rows or reliable edit history.

Rate limiting is 60 requests/minute/key/process and resets on restart; it is not a
distributed quota. Database calls time out after 15 seconds. Database failures
return generic 503. Responses use Cache-Control: no-store.

Deployment: apply the integration SQL migration, deploy backend, then configure
hashes and expiry. Verify missing/wrong keys, optional site filtering and allowed
reads. Rollback: remove integration environment variables (denies reads), roll back
backend commit, then drop only the integration function if desired. Existing
attendance tables, policies and user endpoints are unchanged.

## Read-only manpower status (separate credential)

`GET /api/integration/v1/manpower-status?date=YYYY-MM-DD` takes an explicit
Singapore work date. It reads sites, saved allocations, requests and off-days
in one database snapshot. It does not save, allocate, change employee
status, mark a site off, or send a WhatsApp message. The desktop and mobile
pages, existing endpoints and Attendance API credential are unchanged.

The response contains `work_date`, `timezone` (Asia/Singapore), `generated_at`,
counts, site request statuses, active unallocated workers, unmet requests,
multi-site conflicts, and assignments that need review. Workers unallocated
without a request are visible but not a reason to withhold the distribution.
A site marked not working does not need to request manpower. An existing
allocation to such a site is a blocker. Old archived sites appear for a past
date only when referenced by that date's activity, like the allocation page.

`distribution.ready` is false if there are no saved allocations, a site
request is pending, a request is unmet, a multi-site conflict still requires
confirmation, or a saved assignment needs review. The database does not
verify acknowledgments from WhatsApp, so this endpoint does not infer them
from a worker already being assigned. Continue to handle those cases through
the existing supervisor-confirmation workflow.

When ready, `distribution.message` contains the All sites / Full worker list
text; otherwise it is null. The text includes the current home-leave list
only when the distribution is ready, as the existing preview does. It has no
delivery or approval side effect. `snapshot_version` identifies the response
content without the generation timestamp. If acting on a prior read, recheck
the version and the date; posting, authorization and per-group deduplication
remain the caller's responsibility. The formatter is tested against the
existing browser preview for the supported VCMS roster format.

Server configuration is independent of attendance:

- `VCMS_MANPOWER_INTEGRATION_KEY_HASHES`: one or two comma-separated lowercase
  SHA-256 hashes of dedicated, randomly generated bearer credentials. Use a
  new credential, not the attendance key or an administrator login.
- `VCMS_MANPOWER_INTEGRATION_EXPIRES_AT`: required ISO timestamp with timezone.

Use an HTTPS `Authorization: Bearer <manpower credential>` header. Do not put
raw credentials in source files, URLs, chat, or browser code. The manpower
credential has all-site manpower read access, not attendance or write access.
No FIN, photos, phone numbers, request notes, or documents are returned.
Success responses use `Cache-Control: no-store`. Malformed dates return 422,
missing/wrong credentials return 401 once configured, and expired/unconfigured
credentials or unavailable/mismatched snapshot data fail closed with 503.
Requests are limited to 60/minute/key/backend process, separately from attendance.

For rollout: apply the new read-only SQL function migration, deploy the backend,
and enable this endpoint with the two new settings. The endpoint stays disabled
until configured. Use synthetic/staging data to compare the response with
Requests, By Worker → Unallocated only, and the full distribution preview.
Confirm wrong or absent keys return no worker data. Remove only the manpower
settings for immediate disablement; the attendance settings and UI stay intact.
