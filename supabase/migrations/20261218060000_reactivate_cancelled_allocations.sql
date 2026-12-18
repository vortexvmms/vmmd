-- Atomic allocation correction, using the caller's JWT and existing RLS.
create or replace function public.save_site_allocation(
  p_work_date date, p_site_id uuid, p_worker_ids uuid[], p_reason text default null
) returns jsonb language plpgsql security invoker set search_path=public as $$
declare
  actor uuid := public.my_user_id();
  requested uuid[];
  row_record record;
  old_row jsonb;
  added integer := 0;
  removed integer := 0;
begin
  if not coalesce(public.my_role() in ('admin','general_manager','operation_manager','hr_assistant'),false) then
    raise exception 'Permission denied: only management can edit allocations' using errcode='42501';
  end if;
  if p_work_date is null or p_site_id is null or p_worker_ids is null then
    raise exception 'Date, site and workers are required' using errcode='22023';
  end if;
  select coalesce(array_agg(distinct worker_id.value order by worker_id.value),array[]::uuid[]) into requested
    from unnest(p_worker_ids) as worker_id(value);
  -- Serialize all edits to this date. The lock is released with the transaction.
  perform pg_advisory_xact_lock(hashtextextended(p_work_date::text, 0));
  lock table public.month_locks in share mode;
  if exists(select 1 from public.month_locks where month=date_trunc('month',p_work_date)::date) then
    raise exception 'Payroll month is closed. Contact payroll before correcting this day.' using errcode='42501';
  end if;
  if exists(
    select 1 from public.allocations a
    where a.work_date=p_work_date and a.site_id=p_site_id and a.status='allocated'
      and a.worker_id <> all(requested)
      and exists(select 1 from public.attendance t where t.allocation_id=a.id)
  ) then
    raise exception 'Attendance already exists for a worker being removed. Correct attendance first.' using errcode='23514';
  end if;
  if exists(
    select 1 from public.allocations a
    where a.work_date=p_work_date and a.site_id<>p_site_id and a.status='allocated'
      and a.worker_id=any(requested)
      and not exists(select 1 from public.allocations here where here.work_date=p_work_date
        and here.site_id=p_site_id and here.worker_id=a.worker_id and here.status='allocated')
  ) then
    raise exception 'Worker already allocated to another site on this date' using errcode='23505';
  end if;
  if exists(
    select 1 from public.allocations a join public.attendance t on t.allocation_id=a.id
    where a.work_date=p_work_date and a.site_id=p_site_id and a.status='allocated'
      and t.submitted_at is not null
  ) and exists(
    select 1 from unnest(requested) as worker_id(value) where not exists (
      select 1 from public.allocations a where a.work_date=p_work_date
        and a.site_id=p_site_id and a.worker_id=worker_id.value and a.status='allocated'
    )
  ) and nullif(btrim(p_reason),'') is null then
    raise exception 'Correction reason required for a submitted day' using errcode='22023';
  end if;
  for row_record in
    select * from public.allocations a where a.work_date=p_work_date
      and a.site_id=p_site_id and a.status='allocated' and a.worker_id<>all(requested)
    order by a.id for update
  loop
    old_row := to_jsonb(row_record);
    update public.allocations set status='cancelled',updated_by=actor where id=row_record.id;
    insert into public.audit_log(user_id,action,entity,entity_id,old_value,new_value)
      values(actor,'cancel_allocation','allocation',row_record.id::text,old_row,
        jsonb_build_object('status','cancelled','reason',p_reason));
    removed := removed+1;
  end loop;
  for row_record in select worker_id.value as id from unnest(requested) as worker_id(value) order by worker_id.value loop
    if not exists(select 1 from public.allocations where work_date=p_work_date
                  and site_id=p_site_id and worker_id=row_record.id and status='allocated') then
      select to_jsonb(a) into old_row from public.allocations a
        where a.work_date=p_work_date and a.site_id=p_site_id and a.worker_id=row_record.id for update;
      if old_row is not null then
        update public.allocations set status='allocated',updated_by=actor
          where id=(old_row->>'id')::uuid;
        insert into public.audit_log(user_id,action,entity,entity_id,old_value,new_value)
          values(actor,'reactivate_allocation','allocation',old_row->>'id',old_row,
            jsonb_build_object('status','allocated','reason',p_reason,'worker_id',row_record.id));
      else
        insert into public.allocations(work_date,site_id,worker_id,status,created_by,updated_by)
          values(p_work_date,p_site_id,row_record.id,'allocated',actor,actor);
        insert into public.audit_log(user_id,action,entity,entity_id,old_value,new_value)
          values(actor,'add_allocation','allocation',p_work_date::text||':'||row_record.id::text,null,
            jsonb_build_object('site_id',p_site_id,'worker_id',row_record.id,'reason',p_reason));
      end if;
      added := added+1;
    end if;
  end loop;
  return jsonb_build_object('ok',true,'added',added,'removed',removed);
end $$;
revoke all on function public.save_site_allocation(date,uuid,uuid[],text) from public,anon;
grant execute on function public.save_site_allocation(date,uuid,uuid[],text) to authenticated;

create or replace function public.add_reported_worker(
  p_work_date date, p_worker_id uuid, p_to_site_id uuid,
  p_keep_other boolean default false, p_reason text default null
) returns jsonb language plpgsql security invoker set search_path=public as $$
declare
  actor uuid := public.my_user_id();
  actor_role text := public.my_role();
  source_row public.allocations%rowtype;
  target_row public.allocations%rowtype;
  source_name text;
  submitted_day boolean;
begin
  if not coalesce(actor_role in ('admin','general_manager','operation_manager','hr_assistant',
      'main_sup','wshc_lead','site_sup','safety_sup','wshc','logistics_sup'),false) then
    raise exception 'Permission denied' using errcode='42501';
  end if;
  if actor_role in ('site_sup','safety_sup','wshc','logistics_sup') and
     not exists(select 1 from public.site_supervisors
                where user_id=actor and site_id=p_to_site_id) then
    raise exception 'Permission denied for this site' using errcode='42501';
  end if;
  if p_work_date is null or p_worker_id is null or p_to_site_id is null then
    raise exception 'Date, worker and site are required' using errcode='22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended(p_work_date::text, 0));
  lock table public.month_locks in share mode;
  if exists(select 1 from public.month_locks where month=date_trunc('month',p_work_date)::date) then
    raise exception 'Payroll month is closed. This correction is blocked.' using errcode='42501';
  end if;
  select exists(
    select 1 from public.allocations a join public.attendance t on t.allocation_id=a.id
    where a.work_date=p_work_date and a.site_id=p_to_site_id
      and a.status='allocated' and t.submitted_at is not null
  ) into submitted_day;
  if submitted_day and nullif(btrim(p_reason),'') is null then
    raise exception 'Correction reason required for a submitted day' using errcode='22023';
  end if;
  select * into target_row from public.allocations
    where work_date=p_work_date and worker_id=p_worker_id and site_id=p_to_site_id for update;
  if target_row.id is not null and target_row.status='allocated' then
    return jsonb_build_object('ok',true,'moved',false,'already_here',true);
  end if;
  if (select count(*) from public.allocations where work_date=p_work_date
      and worker_id=p_worker_id and site_id<>p_to_site_id and status='allocated')>1 then
    raise exception 'Worker already has multiple active sites. Review the split day first.' using errcode='23514';
  end if;
  select * into source_row from public.allocations
    where work_date=p_work_date and worker_id=p_worker_id and site_id<>p_to_site_id
      and status='allocated' order by id limit 1 for update;
  if source_row.id is not null then
    select site_name into source_name from public.sites where id=source_row.site_id;
    if not p_keep_other then
      if exists(select 1 from public.attendance where allocation_id=source_row.id
                and submitted_at is not null) then
        raise exception 'Worker already has submitted attendance at another site' using errcode='23514';
      end if;
      if target_row.id is null and exists(select 1 from public.attendance where allocation_id=source_row.id) then
        raise exception 'Worker has attendance at another site. Use split day or correct that attendance first.' using errcode='23514';
      end if;
      if target_row.id is null then
        update public.allocations set site_id=p_to_site_id,updated_by=actor where id=source_row.id;
        insert into public.audit_log(user_id,action,entity,entity_id,old_value,new_value)
          values(actor,'transfer_worker','allocation',source_row.id::text,to_jsonb(source_row),
                 jsonb_build_object('site_id',p_to_site_id,'reason',p_reason));
        return jsonb_build_object('ok',true,'moved',true,'split',false,'from',source_name);
      end if;
      update public.allocations set status='cancelled',updated_by=actor where id=source_row.id;
      insert into public.audit_log(user_id,action,entity,entity_id,old_value,new_value)
        values(actor,'transfer_source_cancelled','allocation',source_row.id::text,to_jsonb(source_row),
               jsonb_build_object('status','cancelled','reason',p_reason));
    end if;
  end if;
  if target_row.id is not null then
    update public.allocations set status='allocated',updated_by=actor where id=target_row.id;
    insert into public.audit_log(user_id,action,entity,entity_id,old_value,new_value)
      values(actor,'reactivate_reported_worker','allocation',target_row.id::text,to_jsonb(target_row),
             jsonb_build_object('status','allocated','reason',p_reason));
  else
    insert into public.allocations(work_date,site_id,worker_id,status,created_by,updated_by)
      values(p_work_date,p_to_site_id,p_worker_id,'allocated',actor,actor);
    insert into public.audit_log(user_id,action,entity,entity_id,old_value,new_value)
      values(actor,'add_reported_worker','allocation',p_work_date::text||':'||p_worker_id::text,null,
             jsonb_build_object('site_id',p_to_site_id,'worker_id',p_worker_id,'reason',p_reason));
  end if;
  return jsonb_build_object('ok',true,'moved',true,'split',p_keep_other and source_row.id is not null,
                            'from',source_name);
end $$;
revoke all on function public.add_reported_worker(date,uuid,uuid,boolean,text) from public,anon;
grant execute on function public.add_reported_worker(date,uuid,uuid,boolean,text) to authenticated;

-- The allocation screen edits the complete day. Keep moves between sites in
-- one transaction, including its cancellation, reactivation and audit writes.
create or replace function public.save_day_allocations(
  p_work_date date, p_assignments jsonb, p_reason text default null
) returns jsonb language plpgsql security invoker set search_path=public as $$
declare
  actor uuid := public.my_user_id();
  assignment record;
  current_row public.allocations%rowtype;
  result_row jsonb;
  added integer := 0;
  removed integer := 0;
  desired_site uuid;
begin
  if not coalesce(public.my_role() in ('admin','general_manager','operation_manager','hr_assistant'),false) then
    raise exception 'Permission denied' using errcode='42501';
  end if;
  if p_work_date is null or p_assignments is null or jsonb_typeof(p_assignments)<>'object' then
    raise exception 'Date and site assignments are required' using errcode='22023';
  end if;
  perform pg_advisory_xact_lock(hashtextextended(p_work_date::text, 0));
  lock table public.month_locks in share mode;
  if exists(select 1 from public.month_locks where month=date_trunc('month',p_work_date)::date) then
    raise exception 'Payroll month is closed. This correction is blocked.' using errcode='42501';
  end if;
  if exists(select 1 from jsonb_each(p_assignments) pair
            where jsonb_typeof(pair.value)<>'array') then
    raise exception 'Invalid site assignments' using errcode='22023';
  end if;
  if exists(
    select 1 from (
      select pair.key::uuid as site_id,worker_id.value::uuid as worker_id
      from jsonb_each(p_assignments) pair,
        jsonb_array_elements_text(pair.value) as worker_id(value)
    ) desired
    where (select count(distinct pair.key) from jsonb_each(p_assignments) pair,
           jsonb_array_elements_text(pair.value) as other_worker(value)
           where other_worker.value=desired.worker_id::text)>1
      and not exists(select 1 from public.allocations a where a.work_date=p_work_date
        and a.worker_id=desired.worker_id and a.site_id=desired.site_id and a.status='allocated')
  ) then
    raise exception 'A worker cannot be allocated to two sites in a normal allocation' using errcode='23505';
  end if;
  -- The submitted attendance guard runs before any status change.
  for current_row in
    select * from public.allocations where work_date=p_work_date and status='allocated'
    order by id for update
  loop
    select pair.key::uuid into desired_site
      from jsonb_each(p_assignments) pair,
           jsonb_array_elements_text(pair.value) as worker_id(value)
      where worker_id.value=current_row.worker_id::text limit 1;
    if not (p_assignments ? current_row.site_id::text) then
      if desired_site is not null then
        raise exception 'Worker already allocated to another site on this date' using errcode='23505';
      end if;
      continue;
    end if;
    if not exists(
      select 1 from jsonb_array_elements_text(p_assignments->current_row.site_id::text)
        as site_worker(value) where site_worker.value=current_row.worker_id::text
    ) then
      if exists(select 1 from public.attendance where allocation_id=current_row.id) then
        raise exception 'Attendance already exists for a worker being moved. Correct attendance first.' using errcode='23514';
      end if;
      update public.allocations set status='cancelled',updated_by=actor where id=current_row.id;
      insert into public.audit_log(user_id,action,entity,entity_id,old_value,new_value)
        values(actor,'cancel_allocation','allocation',current_row.id::text,to_jsonb(current_row),
               jsonb_build_object('status','cancelled','reason',p_reason));
      removed := removed+1;
    end if;
  end loop;
  for assignment in select key,value from jsonb_each(p_assignments) order by key loop
    select public.save_site_allocation(
      p_work_date,assignment.key::uuid,
      array(select jsonb_array_elements_text(assignment.value)::uuid),p_reason
    ) into result_row;
    added := added+(result_row->>'added')::integer;
    removed := removed+(result_row->>'removed')::integer;
  end loop;
  return jsonb_build_object('ok',true,'added',added,'removed',removed);
end $$;
revoke all on function public.save_day_allocations(date,jsonb,text) from public,anon;
grant execute on function public.save_day_allocations(date,jsonb,text) to authenticated;
