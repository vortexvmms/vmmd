-- One consistent, read-only snapshot for the coordinator's chosen Singapore work date.
-- This adds a function only. No dispatch, table changes or existing policy changes.
begin;

create or replace function public.integration_manpower_status_v1(p_work_date date)
returns jsonb
language sql stable security invoker
set search_path = ''
set statement_timeout = '10s'
as $$
  with
  day_allocations as materialized (
    select a.worker_id, a.site_id
    from public.allocations a
    where a.work_date = p_work_date and a.status = 'allocated'
  ),
  day_requests as materialized (
    select distinct r.worker_id, r.site_id
    from public.manpower_requests r
    where r.request_date = p_work_date
  ),
  day_off as materialized (
    select distinct o.site_id
    from public.site_off_days o
    where o.off_date = p_work_date
  ),
  referenced_sites as (
    select site_id from day_allocations
    union
    select site_id from day_requests
    union
    select site_id from day_off
  ),
  referenced_workers as (
    select worker_id from day_allocations
    union
    select worker_id from day_requests
  ),
  snapshot_sites as (
    select s.id, s.site_code, s.site_name, s.status,
           (s.removed_at is not null) as removed
    from public.sites s
    where (s.status = 'active' and s.removed_at is null)
      or s.id in (select site_id from referenced_sites)
  ),
  snapshot_workers as (
    select w.id, w.worker_code, w.name as worker_name, w.status
    from public.workers w
    where w.status in ('active', 'on_leave')
      or w.id in (select worker_id from referenced_workers)
  )
  select jsonb_build_object(
    'work_date', p_work_date,
    'generated_at', statement_timestamp(),
    'sites', coalesce(
      (select jsonb_agg(to_jsonb(s) order by s.site_name, s.id) from snapshot_sites s), '[]'::jsonb
    ),
    'workers', coalesce(
      (select jsonb_agg(to_jsonb(w) order by w.worker_code, w.id) from snapshot_workers w), '[]'::jsonb
    ),
    'allocations', coalesce(
      (select jsonb_agg(to_jsonb(a) order by a.worker_id, a.site_id) from day_allocations a), '[]'::jsonb
    ),
    'requests', coalesce(
      (select jsonb_agg(to_jsonb(r) order by r.worker_id, r.site_id) from day_requests r), '[]'::jsonb
    ),
    'off_site_ids', coalesce(
      (select jsonb_agg(o.site_id order by o.site_id) from day_off o), '[]'::jsonb
    )
  );
$$;

revoke all on function public.integration_manpower_status_v1(date) from public, anon, authenticated;
grant execute on function public.integration_manpower_status_v1(date) to service_role;

commit;
