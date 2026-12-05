\set ON_ERROR_STOP on
-- PRIVATE ephemeral PostgreSQL fixture only. The Vault here is a fake API, not
-- Supabase encryption; every value below is synthetic and not a real credential.
create role anon;
create role authenticated;
create role service_role;
create schema auth;
create table auth.users (id uuid primary key);
insert into auth.users values ('11111111-1111-1111-1111-111111111111');
create schema vault;
create table vault.secrets (
  id uuid primary key default gen_random_uuid(), secret text, name text unique, description text
);
create view vault.decrypted_secrets as select id, secret as decrypted_secret from vault.secrets;
create function vault.create_secret(text, text, text, uuid) returns uuid language sql as $$
  insert into vault.secrets(secret,name,description) values ($1,$2,$3) returning id;
$$;
create function vault.update_secret(uuid, text, text, text, uuid) returns void language sql as $$
  update vault.secrets set secret=$2,name=$3,description=$4 where id=$1;
$$;
create table public.controller_devices (token_hash text primary key, revoked_at timestamptz);
insert into public.controller_devices values (repeat('a',64),null);
\ir ../../migrations/20261127200000_controller_vault_credentials.sql

do $$
begin
  begin
    perform public.controller_credentials_write('app','open_models_server',2,
      '{"key":"SYNTHETIC_TEST_KEY"}',true,false,'11111111-1111-1111-1111-111111111111');
    raise exception 'Baseline unexpectedly accepted the unsupported server credential';
  exception when invalid_parameter_value then
    raise notice 'Baseline reproduced: open_models_server credential rejected';
  end;
end;
$$;

\ir ../../migrations/20261201000000_controller_open_models_credentials.sql

do $$
declare result jsonb; slots jsonb; bundle jsonb; slot_count integer; old_generation text;
begin
  result := public.controller_credentials_write('app','open_models_server',2,
    '{"key":"SYNTHETIC_TEST_KEY"}',true,false,'11111111-1111-1111-1111-111111111111');
  assert result->>'ok' = 'true', 'Server slot2 save failed';
  old_generation := result->>'generation';
  assert old_generation is not null, 'Generation missing';
  result := public.controller_credentials_state();
  select count(*) into slot_count from jsonb_array_elements(result->'slots') s
    where s->>'scope'='app' and s->>'provider'='open_models_server';
  assert slot_count=3, 'Server metadata inventory must expose3 slots';
  assert position('SYNTHETIC_TEST_KEY' in result::text)=0, 'Metadata leaked a fake key';
  bundle := public.controller_credentials_for_device(repeat('a',64));
  assert bundle#>>'{credentials,values,OPEN_MODELS_SERVER_API_KEY_2}'='SYNTHETIC_TEST_KEY',
    'Slot2 did not reach paired device';
  assert (bundle#>'{credentials,managed}') ? 'OPEN_MODELS_SERVER_API_KEY_2', 'Managed slot missing';
  perform public.controller_credentials_write('news','groq',1,
    '{"key":"SYNTHETIC_NEWS_KEY"}',true,false,'11111111-1111-1111-1111-111111111111');
  bundle := public.controller_credentials_for_device(repeat('a',64));
  assert position('SYNTHETIC_NEWS_KEY' in bundle::text)=0, 'News key leaked into app device inventory';
  result := public.controller_credentials_delete('app','open_models_server',2,
    '11111111-1111-1111-1111-111111111111');
  assert result->>'generation' <> old_generation, 'Delete did not rotate generation';
  bundle := public.controller_credentials_for_device(repeat('a',64));
  assert (bundle#>'{credentials,managed}') ? 'OPEN_MODELS_SERVER_API_KEY_2', 'Delete lost tombstone';
  assert not ((bundle#>'{credentials,values}') ? 'OPEN_MODELS_SERVER_API_KEY_2'), 'Delete retained key';
  begin
    perform public.controller_credentials_for_device(repeat('b',64));
    raise exception 'Unpaired device accepted';
  exception when invalid_authorization_specification then null;
  end;
  begin
    perform public.controller_credentials_for_device(null);
    raise exception 'Null device accepted';
  exception when invalid_authorization_specification then null;
  end;
  begin
    insert into public.controller_credential_slots(scope,provider,slot,secret_id,account_id_set)
      values ('news','tavily',2,gen_random_uuid(),true);
    raise exception 'Non-app account_id constraint was dropped';
  exception when check_violation then null;
  end;
  assert not has_function_privilege('anon','public.controller_credentials_state()','EXECUTE');
  assert not has_function_privilege('authenticated','public.controller_credentials_state()','EXECUTE');
  assert has_function_privilege('service_role','public.controller_credentials_state()','EXECUTE');
  assert not has_function_privilege('anon','public.controller_credentials_for_device(text)','EXECUTE');
  assert not has_function_privilege('authenticated','public.controller_credentials_for_device(text)','EXECUTE');
  assert has_function_privilege('service_role','public.controller_credentials_for_device(text)','EXECUTE');
  assert not has_function_privilege('authenticated',
    'public.controller_credentials_write(text,text,integer,text,boolean,boolean,uuid)','EXECUTE');
  assert has_function_privilege('service_role',
    'public.controller_credentials_write(text,text,integer,text,boolean,boolean,uuid)','EXECUTE');
  raise notice 'PASS: server credential save/inventory/device/tombstone/News isolation/auth/CHECK invariants';
end;
$$;
