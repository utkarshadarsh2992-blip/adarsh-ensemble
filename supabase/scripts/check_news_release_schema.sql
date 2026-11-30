-- Read-only compatibility gate. This file must never apply or repair migrations.
-- A missing prerequisite raises an error, so CI cannot deploy incompatible handlers.
WITH required_functions(signature) AS (
  VALUES
    ('public.claim_news_alert_with_cap(uuid,date,integer)'),
    ('public.list_news_alert_retries(integer)'),
    ('public.claim_news_groq_budget(uuid,date,integer,integer,integer)'),
    ('public.release_news_groq_budget(uuid)')
), resolved_functions AS (
  SELECT signature, to_regprocedure(signature) AS function_oid
  FROM required_functions
), issues AS (
  SELECT 'missing RPC: ' || signature AS issue
  FROM resolved_functions
  WHERE function_oid IS NULL
  UNION ALL
  SELECT 'service_role EXECUTE missing: ' || signature
  FROM resolved_functions
  WHERE CASE WHEN function_oid IS NULL THEN false
    ELSE NOT has_function_privilege('service_role', function_oid, 'EXECUTE') END
  UNION ALL
  SELECT 'untrusted role EXECUTE present: ' || signature
  FROM resolved_functions
  WHERE CASE WHEN function_oid IS NULL THEN false
    ELSE has_function_privilege('anon', function_oid, 'EXECUTE')
      OR has_function_privilege('authenticated', function_oid, 'EXECUTE') END
  UNION ALL
  SELECT 'missing table or RLS: public.news_groq_reservations'
  WHERE NOT EXISTS (
    SELECT 1 FROM pg_class
    WHERE oid = to_regclass('public.news_groq_reservations')
      AND relkind = 'r' AND relrowsecurity
  )
  UNION ALL
  SELECT 'missing DELETE grant: service_role on public.seen_news'
  WHERE CASE WHEN to_regclass('public.seen_news') IS NULL THEN true
    ELSE NOT has_table_privilege('service_role', 'public.seen_news', 'DELETE') END
)
SELECT CASE WHEN count(*) = 0 THEN 1
  ELSE ('NEWS_SCHEMA_NOT_READY: reconcile migration history and apply reviewed '
    || '20261129164000_news_alert_quota_and_retry_lookup.sql before deploying functions. '
    || string_agg(issue, '; ' ORDER BY issue))::integer
  END AS news_schema_ready
FROM issues;
