-- Faz 2: Harden CRM/Quote RLS policies, expand safe public site_settings keys, and add PDF Blog columns

ALTER TABLE public.blogs
  ADD COLUMN IF NOT EXISTS pdf_url text DEFAULT '',
  ADD COLUMN IF NOT EXISTS pdf_page_count integer DEFAULT 0,
  ADD COLUMN IF NOT EXISTS icerik_tipi text DEFAULT 'yazi';

ALTER POLICY "Public read safe site_settings only"
  ON public.site_settings
  USING (
    key = ANY (ARRAY[
      'company_info'::text,
      'contact_info'::text,
      'hero_banner'::text,
      'theme_settings'::text,
      'product_transform_settings'::text,
      'social_campaign_assets'::text,
      'instagram_published_tracker'::text,
      'genel'::text,
      'anasayfa'::text,
      'anasayfa_v2'::text,
      'koleksiyon_sayfasi'::text,
      'galeri_sayfasi'::text,
      'iletisim_sayfasi'::text,
      'hakkimizda'::text,
      'module1_product_videos'::text
    ])
  );

ALTER POLICY "crm_customers_select_sales_or_self"
  ON public.crm_customers
  USING (
    (auth.role() = 'service_role'::text)
    OR (public.clerk_user_id() <> ''::text AND clerk_user_id = public.clerk_user_id())
    OR (public.clerk_app_role() = ANY (ARRAY['admin'::text, 'staff'::text]))
    OR (public.clerk_department() = ANY (ARRAY['admin'::text, 'sales'::text, 'factory'::text, 'social_media'::text]))
    OR (public.clerk_org_id() <> ''::text)
  );

ALTER POLICY "crm_customers_public_lazy_update"
  ON public.crm_customers
  USING (
    (auth.role() = 'service_role'::text)
    OR (public.clerk_user_id() <> ''::text AND clerk_user_id = public.clerk_user_id())
    OR (public.clerk_department() = ANY (ARRAY['admin'::text, 'sales'::text]))
  )
  WITH CHECK (
    (auth.role() = 'service_role'::text)
    OR (public.clerk_user_id() <> ''::text AND clerk_user_id = public.clerk_user_id())
    OR (public.clerk_department() = ANY (ARRAY['admin'::text, 'sales'::text]))
  );

ALTER POLICY "crm_customers_public_lazy_insert"
  ON public.crm_customers
  WITH CHECK (
    (auth.role() = 'service_role'::text)
    OR (public.clerk_app_role() = ANY (ARRAY['admin'::text, 'staff'::text]))
    OR (public.clerk_department() = ANY (ARRAY['admin'::text, 'sales'::text]))
    OR (public.clerk_org_id() <> ''::text)
  );

ALTER POLICY "quote_requests_select_all"
  ON public.quote_requests
  USING (
    (auth.role() = 'service_role'::text)
    OR (public.clerk_user_id() <> ''::text AND clerk_user_id = public.clerk_user_id())
    OR (public.clerk_app_role() = ANY (ARRAY['admin'::text, 'staff'::text]))
    OR (public.clerk_department() = ANY (ARRAY['admin'::text, 'sales'::text, 'factory'::text, 'social_media'::text]))
    OR (public.clerk_org_id() <> ''::text)
  );

ALTER POLICY "quote_requests_public_insert"
  ON public.quote_requests
  WITH CHECK (
    (auth.role() = 'service_role'::text)
    OR (public.clerk_app_role() = ANY (ARRAY['admin'::text, 'staff'::text]))
    OR (public.clerk_department() = ANY (ARRAY['admin'::text, 'sales'::text]))
    OR (public.clerk_org_id() <> ''::text)
  );

DO $$
DECLARE
  tbl text;
  pol_sr text;
  pol_st text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY[
    'media_assets',
    'three_d_assets',
    'scene_templates',
    'production_costs',
    'production_events',
    'production_jobs',
    'production_outputs'
  ]
  LOOP
    EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', tbl);
    pol_sr := tbl || '_service_role_all';
    pol_st := tbl || '_staff_all';
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = tbl AND policyname = pol_sr) THEN
      EXECUTE format(
        'CREATE POLICY %I ON public.%I FOR ALL TO public USING (auth.role() = ''service_role''::text) WITH CHECK (auth.role() = ''service_role''::text)',
        pol_sr, tbl
      );
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = tbl AND policyname = pol_st) THEN
      EXECUTE format(
        'CREATE POLICY %I ON public.%I FOR ALL TO public USING ((public.clerk_app_role() = ANY (ARRAY[''admin'',''staff''])) OR (public.clerk_department() = ANY (ARRAY[''admin'',''sales'',''factory'',''social_media''])) OR (public.clerk_org_id() <> ''''::text)) WITH CHECK ((public.clerk_app_role() = ANY (ARRAY[''admin'',''staff''])) OR (public.clerk_department() = ANY (ARRAY[''admin'',''sales'',''factory'',''social_media''])) OR (public.clerk_org_id() <> ''''::text))',
        pol_st, tbl
      );
    END IF;
  END LOOP;
END $$;
