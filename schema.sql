-- Run once in Supabase SQL Editor. Research records are backend-only.
begin;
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
commit;
