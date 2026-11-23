-- Run in Supabase SQL Editor as the researcher. Replace the session ID literal.

-- Session inventory: participant, task, progress, latest saved backend version.
select id, participant_id, source_id, created_at, updated_at,
       state->>'stage' as stage, state->>'version' as turn_version,
       state->>'drawing_version' as drawing_version
from research.sessions
where state is not null
order by created_at desc;

-- Chat transcript, keeping student text even if the Agent call later failed.
select m.created_at, m.role, m.content, r.kind, r.status,
       m.metadata->>'talk_move' as talk_move,
       m.metadata->>'drawing_version' as drawing_version,
       m.request_id
from research.messages m join research.requests r on r.id=m.request_id
where m.session_id='REPLACE_WITH_SESSION_ID'
order by m.id;

-- Every initial/revised submission and associated assessment, chronologically.
select created_at, kind, drawing_version, submission_version,
       snapshot->>'explanation' as written_explanation,
       snapshot->'scene' as diagram, snapshot->'edits' as edits,
       evaluation, request_id
from research.submissions
where session_id='REPLACE_WITH_SESSION_ID'
order by id;

-- Learner model produced by Evaluation for each assessed submission.
select display_name, source_id, submission_version, kind, learner_model,
       evaluation_call_id, request_id, created_at
from research.learner_models
where session_id='REPLACE_WITH_SESSION_ID'
order by submission_id;

-- Actual Agent outputs, including fields not displayed to the participant.
select created_at, role, provider, model, status, input, response,
       parsed_output, usage, elapsed_seconds, error, request_id
from research.agent_calls
where session_id='REPLACE_WITH_SESSION_ID'
order by created_at, id;

-- Internal normalization, workflow, state and cache records for the same chat.
select r.created_at, r.kind, a.name, a.data, a.request_id
from research.artifacts a join research.requests r on r.id=a.request_id
where r.session_id='REPLACE_WITH_SESSION_ID'
order by r.created_at, a.name;
