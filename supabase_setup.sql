-- Supabase initialization.
-- Run this entire file in SQL Editor as postgres.
-- Creates/extends tables, indexes and views. Does not delete data.
begin;

-- Source: schema.sql
-- Run once in Supabase SQL Editor. Research records are backend-only.
create schema if not exists research;
revoke all on schema research from public, anon, authenticated;

create table if not exists research.participants (
  id uuid primary key,
  created_at timestamptz not null default now()
);
create table if not exists research.tasks (
  id text primary key,
  title text not null,
  payload jsonb not null,
  runtime_manifest jsonb not null,
  updated_at timestamptz not null default now()
);
create table if not exists research.sessions (
  id text primary key,
  participant_id uuid not null references research.participants(id),
  source_id text not null,
  runtime_manifest jsonb not null default '{}',
  state jsonb,
  pending_evaluation jsonb,
  browser_case jsonb,
  browser_sequence bigint not null default 0,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index if not exists sessions_owner on research.sessions(participant_id, updated_at desc);
create table if not exists research.requests (
  id uuid primary key,
  session_id text not null references research.sessions(id),
  kind text not null,
  input jsonb not null,
  status text not null default 'running' check(status in ('running','completed','failed','interrupted')),
  public_reply jsonb,
  error jsonb,
  created_at timestamptz not null default now(),
  finished_at timestamptz
);
create index if not exists requests_session on research.requests(session_id, created_at);
create table if not exists research.messages (
  id bigint generated always as identity primary key,
  session_id text not null references research.sessions(id),
  request_id uuid not null references research.requests(id),
  role text not null check(role in ('student','tutor')),
  content text not null,
  metadata jsonb not null default '{}',
  created_at timestamptz not null default now(),
  unique(request_id,role)
);
create table if not exists research.submissions (
  id bigint generated always as identity primary key,
  session_id text not null references research.sessions(id),
  request_id uuid not null unique references research.requests(id),
  kind text not null,
  drawing_version integer,
  submission_version integer,
  snapshot jsonb not null,
  evaluation jsonb,
  created_at timestamptz not null default now()
);
create table if not exists research.events (
  id bigint generated always as identity primary key,
  session_id text not null references research.sessions(id),
  event_key text not null,
  kind text not null,
  data jsonb not null,
  received_at timestamptz not null default now(),
  unique(session_id,event_key)
);
create table if not exists research.agent_calls (
  id uuid primary key,
  session_id text not null references research.sessions(id),
  request_id uuid not null references research.requests(id),
  role text not null,
  provider text not null,
  model text not null,
  status text not null check(status in ('started','completed','incomplete','failed','interrupted')),
  input jsonb not null,
  response jsonb,
  parsed_output jsonb,
  usage jsonb,
  error jsonb,
  elapsed_seconds double precision,
  created_at timestamptz not null default now(),
  finished_at timestamptz
);
create index if not exists calls_request on research.agent_calls(request_id, created_at);
create table if not exists research.artifacts (
  request_id uuid not null references research.requests(id),
  name text not null,
  data jsonb not null,
  primary key(request_id,name)
);
create table if not exists research.files (
  path text primary key,
  mime_type text not null,
  bytes bigint not null,
  sha256 text not null,
  created_at timestamptz not null default now()
);
-- No client grants or RLS policies: only the trusted Python backend accesses
-- the research schema. Ownership is checked on every session API operation.
revoke all on all tables in schema research from public, anon, authenticated;
revoke all on all sequences in schema research from public, anon, authenticated;
alter default privileges in schema research revoke all on tables from public, anon, authenticated;
alter default privileges in schema research revoke all on sequences from public, anon, authenticated;
insert into storage.buckets (id,name,public)
values ('research-files','research-files',false) on conflict(id) do update set public=false;

-- Source: migrations/002_interaction_knowledge.sql
-- Additive extension for the 2026-11-21 interaction / revision / KS design.
-- Existing application inserts remain valid. No historical records are changed.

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

-- Source: migrations/003_participant_names_learner_models.sql
-- Add names and expose the Evaluation Agent result for each evaluated submission.

alter table research.participants add column if not exists display_name text
  check (char_length(btrim(display_name)) between 1 and 120);

create or replace view research.learner_models as
select sub.id as submission_id,
       sub.session_id,
       s.participant_id,
       p.display_name,
       s.source_id,
       sub.submission_version,
       sub.drawing_version,
       sub.kind,
       case when jsonb_typeof(sub.evaluation) = 'object' then sub.evaluation
            else r.public_reply->'evaluation' end as learner_model,
       call.id as evaluation_call_id,
       sub.request_id,
       sub.created_at
from research.submissions sub
join research.sessions s on s.id = sub.session_id
join research.participants p on p.id = s.participant_id
join research.requests r on r.id = sub.request_id
left join lateral (
  select a.id from research.agent_calls a
  where a.request_id = sub.request_id and a.session_id = sub.session_id
    and a.role in ('evaluation', 'AnnotatedEvaluationResult') and a.status = 'completed'
  order by a.created_at desc, a.id desc limit 1
) call on true
where r.status = 'completed'
  and r.public_reply->'evaluation_updated' is distinct from 'false'::jsonb
  and (jsonb_typeof(sub.evaluation) = 'object' or jsonb_typeof(r.public_reply->'evaluation') = 'object');

comment on view research.learner_models is
  'Evaluation Agent results committed with submitted work. Separate from simulator knowledge states and Knowledge Trace updates.';
revoke all on research.learner_models from public, anon, authenticated;

commit;
