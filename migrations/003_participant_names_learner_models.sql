-- Add names and expose the Evaluation Agent result for each evaluated submission.
begin;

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
