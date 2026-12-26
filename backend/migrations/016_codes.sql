CREATE TABLE IF NOT EXISTS public.quota_codes (
 digest text PRIMARY KEY, minutes int NOT NULL CHECK(minutes BETWEEN 0 AND 1440),
 summaries int NOT NULL CHECK(summaries BETWEEN 0 AND 500),
 redeemed_by uuid REFERENCES public.users(id), redeemed_on date,
 CHECK(minutes+summaries>0));
REVOKE ALL ON public.quota_codes FROM PUBLIC,app_runtime;
CREATE OR REPLACE FUNCTION public.redeem_code(h text) RETURNS boolean
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE u uuid := current_setting('app.user_id')::uuid;
BEGIN
 UPDATE public.quota_codes SET redeemed_by=u,redeemed_on=current_date
 WHERE digest=h AND redeemed_by IS NULL AND u IS NOT NULL;
 RETURN FOUND;
END $$;
CREATE OR REPLACE FUNCTION public.today_bonus() RETURNS TABLE(m bigint,s bigint)
 LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT coalesce(sum(minutes),0),coalesce(sum(summaries),0) FROM public.quota_codes
 WHERE redeemed_by=current_setting('app.user_id')::uuid AND redeemed_on=current_date
$$;
REVOKE ALL ON FUNCTION public.redeem_code(text),public.today_bonus() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.redeem_code(text),public.today_bonus() TO app_runtime;
