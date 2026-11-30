-- Additive News alert safety primitives. Apply only through the migration workflow;
-- this audit worktree does not apply database changes.

grant delete on table public.seen_news to service_role;

create or replace function public.claim_news_alert_with_cap(
  p_news_id uuid,
  p_day date,
  p_alert_cap integer
) returns boolean
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_used integer;
begin
  if p_news_id is null or p_day is null or coalesce(p_alert_cap, 0) <= 0 then
    return false;
  end if;

  -- Serialize all alert reservations for a local day, not just duplicate claims
  -- for one news id, so concurrent scorer invocations cannot exceed the cap.
  perform pg_advisory_xact_lock(hashtext('adarsh-news-alert-cap-v1:' || p_day::text));

  -- An acknowledged delivery must never be resent merely because updating the
  -- item row failed after the provider accepted the message.
  if exists (
    select 1 from public.alert_log
    where news_id = p_news_id and day_local = p_day and kind = 'alert' and ok
  ) then
    return false;
  end if;

  select count(*)::integer into v_used
  from (
    select news_id from public.news_alert_claims where day_local = p_day
    union
    select news_id from public.alert_log
    where day_local = p_day and kind = 'alert' and ok and news_id is not null
  ) used;
  if v_used >= p_alert_cap then
    return false;
  end if;

  insert into public.news_alert_claims(news_id, day_local)
  values (p_news_id, p_day)
  on conflict do nothing;
  return found;
end;
$$;

revoke all on function public.claim_news_alert_with_cap(uuid, date, integer) from public, anon, authenticated;
grant execute on function public.claim_news_alert_with_cap(uuid, date, integer) to service_role;

-- Retry rows are already explicitly indexed in kv by news id. Returning only
-- those rows avoids dropping retries solely because the news item is older than
-- an arbitrary creation-time scan window.
create or replace function public.list_news_alert_retries(p_limit integer default 1000)
returns setof public.news_items
language sql
stable
security definer
set search_path = pg_catalog, public, pg_temp
as $$
  select n.*
  from public.news_items n
  join public.kv k on k.key = 'news:alert-retry:' || n.id::text
  where n.status = 'scored'
    and n.alerted_at is null
    and jsonb_typeof(k.value) = 'object'
    and (k.value ->> 'attempts') in ('1', '2')
    and jsonb_typeof(k.value -> 'next_at') = 'string'
    and not exists (
      select 1 from public.alert_log a
      where a.news_id = n.id and a.kind = 'alert' and a.ok
    )
  order by n.created_at desc
  limit greatest(1, least(coalesce(p_limit, 1000), 1000));
$$;

revoke all on function public.list_news_alert_retries(integer) from public, anon, authenticated;
grant execute on function public.list_news_alert_retries(integer) to service_role;


-- Reserve a conservative token ceiling and one call before a Groq request. Actual
-- usage is recorded first, then the reservation is released; a crashed call can
-- only reduce remaining capacity for that UTC day, never permit a cap overrun.
create table if not exists public.news_groq_reservations (
  reservation_id uuid primary key,
  day date not null,
  tokens integer not null check (tokens >= 0),
  created_at timestamptz not null default now()
);
alter table public.news_groq_reservations enable row level security;
revoke all on table public.news_groq_reservations from public, anon, authenticated;
create index if not exists news_groq_reservations_day_idx on public.news_groq_reservations(day);

create or replace function public.claim_news_groq_budget(
  p_reservation_id uuid,
  p_day date,
  p_tokens integer,
  p_token_cap integer,
  p_call_cap integer
) returns boolean
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_tokens bigint;
  v_calls bigint;
  v_reserved_tokens bigint;
  v_reserved_calls bigint;
begin
  if p_reservation_id is null or p_day is null or coalesce(p_tokens, -1) < 0
    or coalesce(p_token_cap, 0) <= 0 or coalesce(p_call_cap, 0) <= 0 then
    return false;
  end if;
  perform pg_advisory_xact_lock(hashtext('adarsh-news-groq-budget-v1:' || p_day::text));
  delete from public.news_groq_reservations where day < p_day;

  select coalesce(sum(tokens_in::bigint + tokens_out::bigint), 0), coalesce(sum(calls), 0)
    into v_tokens, v_calls
  from public.ai_usage
  where day = p_day and provider = 'groq';
  select coalesce(sum(tokens), 0), count(*)
    into v_reserved_tokens, v_reserved_calls
  from public.news_groq_reservations
  where day = p_day;

  if v_tokens + v_reserved_tokens + p_tokens > p_token_cap
    or v_calls + v_reserved_calls + 1 > p_call_cap then
    return false;
  end if;
  insert into public.news_groq_reservations(reservation_id, day, tokens)
  values (p_reservation_id, p_day, p_tokens)
  on conflict (reservation_id) do nothing;
  return found;
end;
$$;

create or replace function public.release_news_groq_budget(p_reservation_id uuid)
returns boolean
language sql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
  delete from public.news_groq_reservations where reservation_id = p_reservation_id returning true;
$$;

revoke all on function public.claim_news_groq_budget(uuid, date, integer, integer, integer) from public, anon, authenticated;
revoke all on function public.release_news_groq_budget(uuid) from public, anon, authenticated;
grant execute on function public.claim_news_groq_budget(uuid, date, integer, integer, integer) to service_role;
grant execute on function public.release_news_groq_budget(uuid) to service_role;
