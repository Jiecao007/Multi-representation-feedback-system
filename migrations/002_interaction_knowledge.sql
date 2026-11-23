-- Additive extension for the 2026-11-21 interaction / revision / KS design.
-- Existing application inserts remain valid. No historical records are changed.
begin;

create table if not exists research.responses (
  id text primary key default ('response_' || gen_random_uuid()::text),
  task_id text references research.tasks(id),
  participant_id uuid references research.participants(id),
  scene jsonb,
  written_explanation text not null default '',
  original_asset_path text references research.files(path),
  metadata jsonb not null default '{}',
  created_at timestamptz not null default now()
);
comment on table research.responses is
  'Initial student response or shared example; session revisions are in submissions.';

alter table research.participants
  add column if not exists participant_type text not null default 'human'
    check (participant_type in ('human','simulated'));
alter table research.sessions
  add column if not exists initial_response_id text references research.responses(id),
  add column if not exists experiment_id text,
  add column if not exists profile_snapshot jsonb not null default '{}';

alter table research.submissions
  add column if not exists parent_submission_id bigint references research.submissions(id),
  add column if not exists screenshot_asset_path text references research.files(path);

create table if not exists research.knowledge_states (
  id uuid primary key default gen_random_uuid(),
  session_id text not null references research.sessions(id),
  version_no integer not null check (version_no >= 0),
  state jsonb not null check (jsonb_typeof(state) = 'object'),
  source_type text not null check (source_type in ('initial_assessment','kt_commit','imported')),
  source_call_id uuid references research.agent_calls(id),
  source_turn_id bigint references research.messages(id),
  created_at timestamptz not null default now(),
  unique (session_id,version_no),
  unique (session_id,id)
);
comment on table research.knowledge_states is
  'Versioned committed KS. Expected categories: known, unknown, misconception. Not a KT proposal or a mastery score.';

alter table research.messages
  add column if not exists submission_id bigint references research.submissions(id),
  add column if not exists screenshot_asset_path text references research.files(path),
  add column if not exists learner_used_ks_id uuid;
-- A learner's actual input state must belong to the same session.
do $$ begin
  if not exists (select 1 from pg_constraint
                 where conrelid='research.messages'::regclass
                   and conname='messages_learner_ks_session_fk') then
    alter table research.messages add constraint messages_learner_ks_session_fk
      foreign key(session_id,learner_used_ks_id)
      references research.knowledge_states(session_id,id);
  end if;
end $$;

alter table research.agent_calls
  add column if not exists trigger_turn_id bigint references research.messages(id),
  add column if not exists submission_id bigint references research.submissions(id);
comment on column research.agent_calls.role is
  'Agent role, e.g. task_goal, evaluation, transformation, tutor, initial_assessment, learner, knowledge_trace.';

create table if not exists research.knowledge_updates (
  id uuid primary key default gen_random_uuid(),
  session_id text not null references research.sessions(id),
  teacher_turn_id bigint references research.messages(id),
  kt_call_id uuid references research.agent_calls(id),
  before_state_id uuid not null,
  proposed_state jsonb check (jsonb_typeof(proposed_state) = 'object'),
  after_state_id uuid,
  outcome text not null check (outcome in ('applied','not_applied','no_change','rejected','interrupted')),
  uptake_probability double precision check (uptake_probability between 0 and 1),
  uptake_draw double precision check (uptake_draw >= 0 and uptake_draw < 1),
  validation_result jsonb,
  created_at timestamptz not null default now(),
  foreign key (session_id,before_state_id) references research.knowledge_states(session_id,id),
  foreign key (session_id,after_state_id) references research.knowledge_states(session_id,id),
  check (outcome = 'interrupted' or after_state_id is not null)
);
comment on table research.knowledge_updates is
  'One KT check: prior KS, proposal, validation/uptake decision, actual committed KS. No change can reuse the prior state ID.';

create index if not exists messages_session_order on research.messages(session_id,id);
create index if not exists submissions_session_order on research.submissions(session_id,id);
create index if not exists calls_trigger_turn on research.agent_calls(trigger_turn_id);
create index if not exists knowledge_updates_session_time on research.knowledge_updates(session_id,created_at);

-- Read-only chronological report; agent_calls retains the complete call inputs.
-- An unlinked legacy call is shown alongside the Tutor row of its request.
-- Explicit trigger_turn_id takes priority for newly integrated agents.
create or replace view research.interaction_timeline as
select
  m.id as turn_id,
  m.session_id as interaction_id,
  s.participant_id as user_id,
  s.initial_response_id as response_id,
  row_number() over (partition by m.session_id order by m.id) as sequence_no,
  m.request_id as exchange_id,
  m.role,
  r.kind as event_type,
  r.status as request_status,
  m.content,
  m.metadata->'talk_moves' as talk_moves,
  coalesce(m.submission_id, sub.id) as response_version_id,
  m.screenshot_asset_path,
  m.learner_used_ks_id,
  ks.state as learner_used_ks,
  s.state->>'learning_goal' as learning_goal,
  coalesce(calls.outputs, '[]'::jsonb) as agent_outputs,
  coalesce(updates.outputs, '[]'::jsonb) as knowledge_updates,
  m.created_at
from research.messages m
join research.sessions s on s.id=m.session_id
join research.requests r on r.id=m.request_id
left join research.submissions sub on sub.request_id=m.request_id
left join research.knowledge_states ks on ks.id=m.learner_used_ks_id
left join lateral (
  select jsonb_agg(jsonb_build_object(
    'call_id', a.id, 'agent_type', a.role, 'status', a.status,
    'raw_output', a.response, 'parsed_output', a.parsed_output,
    'usage', a.usage, 'error', a.error
  ) order by a.created_at,a.id) as outputs
  from research.agent_calls a
  where a.session_id=m.session_id and
    (a.trigger_turn_id=m.id or
     (a.trigger_turn_id is null and a.request_id=m.request_id and m.role='tutor'))
) calls on true
left join lateral (
  select jsonb_agg(jsonb_build_object(
    'update_id', u.id, 'kt_call_id', u.kt_call_id,
    'ks_before', b.state, 'kt_proposed_ks', u.proposed_state,
    'ks_after', f.state, 'outcome', u.outcome,
    'uptake_probability', u.uptake_probability, 'uptake_draw', u.uptake_draw,
    'validation_result', u.validation_result
  ) order by u.created_at,u.id) as outputs
  from research.knowledge_updates u
  join research.knowledge_states b on b.id=u.before_state_id
  left join research.knowledge_states f on f.id=u.after_state_id
  where u.session_id=m.session_id and u.teacher_turn_id=m.id
) updates on true;

create or replace view research.transformations as
select a.id as trans_id, a.session_id as interaction_id,
       s.participant_id as user_id, s.initial_response_id as response_id,
       a.request_id, a.status, a.parsed_output as transformation_results,
       a.response as raw_output, a.created_at
from research.agent_calls a join research.sessions s on s.id=a.session_id
where a.role='transformation';

-- Keep all new records backend-only, just like the existing research tables.
revoke all on schema research from public, anon, authenticated;
revoke all on all tables in schema research from public, anon, authenticated;
revoke all on all sequences in schema research from public, anon, authenticated;
commit;
