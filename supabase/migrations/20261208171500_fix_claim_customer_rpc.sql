-- Fix 42702 ambiguous column reference "customer_id" inside claim_customer_by_clerk
CREATE OR REPLACE FUNCTION public.claim_customer_by_clerk(
  p_clerk_user_id TEXT,
  p_phone TEXT DEFAULT NULL,
  p_email TEXT DEFAULT NULL,
  p_full_name TEXT DEFAULT NULL
)
RETURNS TABLE (
  customer_id UUID,
  claimed_now BOOLEAN,
  linked_leads_count BIGINT
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
#variable_conflict use_column
DECLARE
  v_norm_phone TEXT;
  v_clean_email TEXT;
  v_existing public.customers%ROWTYPE;
  v_by_phone public.customers%ROWTYPE;
  v_by_email public.customers%ROWTYPE;
  v_target_id UUID;
  v_claimed BOOLEAN := false;
BEGIN
  IF p_clerk_user_id IS NULL OR trim(p_clerk_user_id) = '' THEN
    RAISE EXCEPTION 'p_clerk_user_id zorunludur';
  END IF;

  v_norm_phone := public.normalize_tr_phone(p_phone);
  v_clean_email := NULLIF(lower(trim(COALESCE(p_email, ''))), '');

  SELECT c.* INTO v_existing FROM public.customers AS c WHERE c.clerk_user_id = p_clerk_user_id LIMIT 1;

  IF v_norm_phone IS NOT NULL THEN
    SELECT c.* INTO v_by_phone FROM public.customers AS c WHERE c.phone = v_norm_phone LIMIT 1;
  END IF;

  IF v_by_phone.id IS NULL AND v_clean_email IS NOT NULL THEN
    SELECT c.* INTO v_by_email
    FROM public.customers AS c
    WHERE lower(c.email) = v_clean_email
    ORDER BY (c.clerk_user_id IS NULL) DESC, c.created_at ASC
    LIMIT 1;
  END IF;

  IF v_existing.id IS NOT NULL THEN
    v_target_id := v_existing.id;

    IF v_by_phone.id IS NOT NULL AND v_by_phone.id <> v_existing.id AND v_by_phone.clerk_user_id IS NULL THEN
      UPDATE public.leads_and_quotes AS lq SET customer_id = v_existing.id WHERE lq.customer_id = v_by_phone.id;
      DELETE FROM public.customers AS c WHERE c.id = v_by_phone.id;
      v_claimed := true;
    END IF;

    UPDATE public.customers AS c
    SET
      full_name = COALESCE(NULLIF(trim(c.full_name), ''), p_full_name, c.full_name),
      email = COALESCE(NULLIF(trim(c.email), ''), v_clean_email, c.email),
      updated_at = now()
    WHERE c.id = v_existing.id;
  ELSIF v_by_phone.id IS NOT NULL AND v_by_phone.clerk_user_id IS NULL THEN
    UPDATE public.customers AS c
    SET
      clerk_user_id = p_clerk_user_id,
      email = COALESCE(c.email, v_clean_email),
      full_name = COALESCE(NULLIF(trim(c.full_name), ''), p_full_name, c.full_name),
      updated_at = now()
    WHERE c.id = v_by_phone.id
    RETURNING c.id INTO v_target_id;
    v_claimed := true;
  ELSIF v_by_email.id IS NOT NULL AND v_by_email.clerk_user_id IS NULL THEN
    UPDATE public.customers AS c
    SET
      clerk_user_id = p_clerk_user_id,
      phone = COALESCE(NULLIF(trim(c.phone), ''), v_norm_phone, c.phone),
      full_name = COALESCE(NULLIF(trim(c.full_name), ''), p_full_name, c.full_name),
      updated_at = now()
    WHERE c.id = v_by_email.id
    RETURNING c.id INTO v_target_id;
    v_claimed := true;
  ELSE
    IF v_norm_phone IS NOT NULL OR v_clean_email IS NOT NULL THEN
      INSERT INTO public.customers (clerk_user_id, full_name, phone, email)
      VALUES (
        p_clerk_user_id,
        COALESCE(NULLIF(trim(COALESCE(p_full_name, '')), ''), 'Web Müşterisi'),
        COALESCE(v_norm_phone, 'clerk:' || p_clerk_user_id),
        v_clean_email
      )
      ON CONFLICT (phone) DO UPDATE SET
        clerk_user_id = COALESCE(public.customers.clerk_user_id, EXCLUDED.clerk_user_id),
        email = COALESCE(public.customers.email, EXCLUDED.email),
        updated_at = now()
      RETURNING public.customers.id INTO v_target_id;
    END IF;
  END IF;

  RETURN QUERY
  SELECT
    v_target_id AS customer_id,
    v_claimed AS claimed_now,
    COALESCE((SELECT count(*) FROM public.leads_and_quotes AS lq WHERE lq.customer_id = v_target_id), 0::BIGINT) AS linked_leads_count;
END;
$$;
