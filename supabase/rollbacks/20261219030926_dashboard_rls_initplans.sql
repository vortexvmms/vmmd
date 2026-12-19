-- Restore the policy expressions captured before dashboard_rls_initplans.
ALTER POLICY "alloc_full_all" ON public."allocations" USING (is_full());
ALTER POLICY "alloc_manager_read" ON public."allocations" USING (is_manager());
ALTER POLICY "alloc_payroll_read" ON public."allocations" USING ((my_role() = 'payroll'::text));
ALTER POLICY "alloc_sitesup_read" ON public."allocations" USING ((is_supervisor() AND (site_id IN ( SELECT my_site_ids() AS my_site_ids))));
ALTER POLICY "att_admin_all" ON public."attendance" USING (is_full());
ALTER POLICY "att_manager_update" ON public."attendance" USING (is_manager());
ALTER POLICY "att_read_manager_payroll" ON public."attendance" USING ((is_manager() OR (my_role() = 'payroll'::text)));
ALTER POLICY "att_sitesup_read" ON public."attendance" USING ((is_supervisor() AND (allocation_id IN ( SELECT a.id
   FROM allocations a
  WHERE (a.site_id IN ( SELECT my_site_ids() AS my_site_ids))))));
ALTER POLICY "att_sitesup_update" ON public."attendance" USING ((is_supervisor() AND (allocation_id IN ( SELECT a.id
   FROM allocations a
  WHERE (a.site_id IN ( SELECT my_site_ids() AS my_site_ids))))));
ALTER POLICY "att_write_insert" ON public."attendance" WITH CHECK ((is_full() OR is_manager() OR is_supervisor()));
ALTER POLICY "sitesup_admin_all" ON public."site_supervisors" USING (is_full());
ALTER POLICY "sitesup_read_all" ON public."site_supervisors" USING ((my_role() IS NOT NULL));
ALTER POLICY "sites_admin_all" ON public."sites" USING (is_full());
ALTER POLICY "sites_read_all" ON public."sites" USING ((my_role() IS NOT NULL));
ALTER POLICY "users_admin_all" ON public."users" USING (is_full());
ALTER POLICY "users_read_self" ON public."users" USING ((auth_uid = auth.uid()));
ALTER POLICY "workers_admin_all" ON public."workers" USING (is_full());
ALTER POLICY "workers_read_all" ON public."workers" USING ((my_role() IS NOT NULL));
