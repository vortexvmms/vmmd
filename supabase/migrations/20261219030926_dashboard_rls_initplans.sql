-- Cache row-independent role checks once per statement (PostgreSQL initPlans).
-- Preserve each policy's predicate, roles, command, and permissive/restrictive mode.
-- Keep home_dashboard_agg SECURITY INVOKER and all existing RLS boundaries.

ALTER POLICY "alloc_full_all" ON public."allocations" USING ((select public.is_full()));
ALTER POLICY "alloc_manager_read" ON public."allocations" USING ((select public.is_manager()));
ALTER POLICY "alloc_payroll_read" ON public."allocations" USING (((select public.my_role()) = 'payroll'::text));
ALTER POLICY "alloc_sitesup_read" ON public."allocations" USING (((select public.is_supervisor()) AND (site_id IN ( SELECT my_site_ids() AS my_site_ids))));
ALTER POLICY "att_admin_all" ON public."attendance" USING ((select public.is_full()));
ALTER POLICY "att_manager_update" ON public."attendance" USING ((select public.is_manager()));
ALTER POLICY "att_read_manager_payroll" ON public."attendance" USING (((select public.is_manager()) OR ((select public.my_role()) = 'payroll'::text)));
ALTER POLICY "att_sitesup_read" ON public."attendance" USING (((select public.is_supervisor()) AND (allocation_id IN ( SELECT a.id
   FROM allocations a
  WHERE (a.site_id IN ( SELECT my_site_ids() AS my_site_ids))))));
ALTER POLICY "att_sitesup_update" ON public."attendance" USING (((select public.is_supervisor()) AND (allocation_id IN ( SELECT a.id
   FROM allocations a
  WHERE (a.site_id IN ( SELECT my_site_ids() AS my_site_ids))))));
ALTER POLICY "att_write_insert" ON public."attendance" WITH CHECK (((select public.is_full()) OR (select public.is_manager()) OR (select public.is_supervisor())));
ALTER POLICY "sitesup_admin_all" ON public."site_supervisors" USING ((select public.is_full()));
ALTER POLICY "sitesup_read_all" ON public."site_supervisors" USING (((select public.my_role()) IS NOT NULL));
ALTER POLICY "sites_admin_all" ON public."sites" USING ((select public.is_full()));
ALTER POLICY "sites_read_all" ON public."sites" USING (((select public.my_role()) IS NOT NULL));
ALTER POLICY "users_admin_all" ON public."users" USING ((select public.is_full()));
ALTER POLICY "users_read_self" ON public."users" USING ((auth_uid = (select auth.uid())));
ALTER POLICY "workers_admin_all" ON public."workers" USING ((select public.is_full()));
ALTER POLICY "workers_read_all" ON public."workers" USING (((select public.my_role()) IS NOT NULL));
