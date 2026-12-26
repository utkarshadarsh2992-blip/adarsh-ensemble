-- Repair the original GLM identifier typo for installations that already ran the initial seed.
-- Append a new revision only when revision 1 is still the untouched bundled seed. Never rewrite
-- or supersede a Controller configuration that an owner has saved as a later revision.
do $$
declare
  v_revision bigint;
  v_config jsonb;
  v_actor_id uuid;
  v_reason text;
  v_models jsonb;
begin
  perform pg_advisory_xact_lock(hashtext('adarsh-controller-config-v1'));

  select revision, config, actor_id, reason
    into v_revision, v_config, v_actor_id, v_reason
    from public.controller_config_revisions
    order by revision desc
    limit 1
    for update;

  if not found or v_revision <> 1 or v_actor_id is not null
     or v_reason is distinct from 'Initial bundled controller defaults' then
    return;
  end if;

  if not exists (
    select 1
      from jsonb_array_elements(v_config -> 'models') as item(model)
      where model ->> 'label' = 'glm-5-3-flash'
        and model ->> 'provider' = 'nvidia'
        and model ->> 'model' = 'z-ai/glm-5-3-flash'
  ) then
    return;
  end if;

  if exists (
    select 1
      from jsonb_array_elements(v_config -> 'models') as item(model)
      where model ->> 'label' = 'glm-5.3-flash'
  ) then
    return;
  end if;

  select jsonb_agg(
    case
      when model ->> 'label' = 'glm-5-3-flash'
       and model ->> 'provider' = 'nvidia'
       and model ->> 'model' = 'z-ai/glm-5-3-flash'
      then jsonb_set(jsonb_set(model, '{label}', '"glm-5.3-flash"'::jsonb),
                     '{model}', '"z-ai/glm-5.3-flash"'::jsonb)
      else model
    end
    order by ordinal
  )
    into v_models
    from jsonb_array_elements(v_config -> 'models') with ordinality as item(model, ordinal);

  v_config := jsonb_set(v_config, '{models}', v_models);
  insert into public.controller_config_revisions(revision, config, actor_id, reason)
    values (2, v_config, null, 'Correct GLM 5.3 Flash ID in untouched initial defaults');
end;
$$;
