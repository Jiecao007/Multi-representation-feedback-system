/* Real PostgreSQL SQL semantics via an isolated PGlite engine; no cloud writes.
 * npm install --prefix /tmp/unc-dialogue-db-check @electric-sql/pglite
 * PGLITE_MODULE=/tmp/unc-dialogue-db-check/node_modules/@electric-sql/pglite/dist/index.js node tests/check_database.mjs
 */
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
const { PGlite } = await import(process.env.PGLITE_MODULE || '@electric-sql/pglite');
const db = new PGlite();
const setup = await readFile(new URL('../supabase_setup.sql', import.meta.url), 'utf8');
await db.exec(`create role anon; create role authenticated;
  create schema storage;
  create table storage.buckets(id text primary key,name text not null,public boolean not null);`);
await db.exec(setup);
await db.exec(setup); // An accidental second Run must preserve records/structure.
const inventory = await db.query(`select table_type,count(*)::int as n from information_schema.tables
  where table_schema='research' group by table_type order by table_type`);
assert.deepEqual(inventory.rows,[{table_type:'BASE TABLE',n:13},{table_type:'VIEW',n:3}]);
const pid='00000000-0000-0000-0000-000000000001';
const rid='00000000-0000-0000-0000-000000000002';
const call='00000000-0000-0000-0000-000000000003';
const ks='00000000-0000-0000-0000-000000000004';
const otherKs='00000000-0000-0000-0000-000000000005';
await db.query('insert into research.participants(id) values($1)',[pid]);
await db.query(`insert into research.tasks(id,title,payload,runtime_manifest) values('math','Number line','{}','{}')`);
await db.query(`insert into research.responses(id,task_id,scene) values('response_example','math','{"objects":[]}')`);
// Insert exactly the fields used by the existing backend; new columns optional.
await db.query(`insert into research.sessions(id,participant_id,source_id)
  values('session_test',$1,'math'),('session_other',$1,'math')`,[pid]);
await db.query(`update research.sessions set initial_response_id='response_example',
  state='{"learning_goal":"Explain signed movement."}' where id='session_test'`);
await db.query(`insert into research.requests(id,session_id,kind,input,status)
  values($1,'session_test','submission','{}','completed')`,[rid]);
const student = await db.query(`insert into research.messages(session_id,request_id,role,content)
  values('session_test',$1,'student','My explanation') returning id`,[rid]);
const tutor = await db.query(`insert into research.messages(session_id,request_id,role,content,metadata)
  values('session_test',$1,'tutor','What does direction mean?','{"talk_moves":["invite_elaboration_reasoning"]}') returning id`,[rid]);
await db.query(`insert into research.submissions(session_id,request_id,kind,snapshot,evaluation)
  values('session_test',$1,'submission','{"scene":{},"explanation":"My explanation"}','{"issues_to_address":[]}')`,[rid]);
await db.query(`insert into research.agent_calls(id,session_id,request_id,role,provider,model,status,input,response,parsed_output)
  values($1,'session_test',$2,'evaluation','offline','offline-model','completed','{}',
  '{"internal_field":"preserved"}','{"issues_to_address":[]}')`,[call,rid]);
assert.deepEqual((await db.query(`select display_name, learner_model, evaluation_call_id from research.learner_models`)).rows,
  [{display_name:null, learner_model:{issues_to_address:[]}, evaluation_call_id:call}]);
await db.query(`update research.participants set display_name='李 佳' where id=$1`,[pid]);
const checklist={sub_kcs:[{id:'direction',content:'Direction represents sign.',status:'demonstrated',checklist:[]}]};
await db.query(`update research.submissions set evaluation=$1 where request_id=$2`,[checklist,rid]);
assert.deepEqual((await db.query(`select display_name, learner_model, evaluation_call_id from research.learner_models`)).rows,
  [{display_name:'李 佳', learner_model:checklist, evaluation_call_id:call}]);
await db.query(`update research.requests set public_reply='{"evaluation_updated":false}' where id=$1`,[rid]);
assert.deepEqual((await db.query(`select * from research.learner_models`)).rows,[]);
await db.query(`update research.requests set public_reply='{"evaluation_updated":true}' where id=$1`,[rid]);
await assert.rejects(db.query(`update research.participants set display_name='' where id=$1`,[pid]), e=>e.code==='23514');
await db.query(`insert into research.knowledge_states(id,session_id,version_no,state,source_type) values
  ($1,'session_test',0,'{"known":[],"unknown":["direction"],"misconception":[]}','initial_assessment'),
  ($2,'session_other',0,'{"known":[],"unknown":[],"misconception":[]}','imported')`,[ks,otherKs]);
await db.query(`update research.messages set learner_used_ks_id=$1 where id=$2`,[ks,student.rows[0].id]);
await db.query(`insert into research.knowledge_updates(session_id,teacher_turn_id,before_state_id,proposed_state,
  after_state_id,outcome,uptake_probability,uptake_draw) values
  ('session_test',$1,$2,'{"known":["direction"],"unknown":[],"misconception":[]}',$2,'not_applied',0.6,0.9)`,
  [tutor.rows[0].id,ks]);
const timeline=await db.query(`select * from research.interaction_timeline where interaction_id='session_test' order by sequence_no`);
assert.equal(timeline.rows.length,2);
assert.deepEqual(timeline.rows.map(r=>r.sequence_no),[1,2]);
assert.equal(timeline.rows[0].response_id,'response_example');
assert.deepEqual(timeline.rows[0].learner_used_ks.known,[]);
assert.equal(timeline.rows[0].agent_outputs.length,0);
assert.equal(timeline.rows[1].agent_outputs[0].raw_output.internal_field,'preserved');
assert.deepEqual(timeline.rows[1].knowledge_updates[0].ks_after.known,[]);
assert.deepEqual(timeline.rows[1].knowledge_updates[0].kt_proposed_ks.known,['direction']);
await assert.rejects(db.query(`update research.messages set learner_used_ks_id=$1 where id=$2`,
  [otherKs,student.rows[0].id]), e=>e.code==='23503');
await assert.rejects(db.query(`insert into research.knowledge_updates(session_id,before_state_id,after_state_id,outcome)
  values('session_test',$1,$2,'applied')`,[ks,otherKs]), e=>e.code==='23503');
const permissions=await db.query(`select has_schema_privilege('anon','research','usage') as anon,
  has_schema_privilege('authenticated','research','usage') as authenticated`);
assert.deepEqual(permissions.rows,[{anon:false,authenticated:false}]);
assert.deepEqual((await db.query(`select public from storage.buckets where id='research-files'`)).rows,[{public:false}]);
await db.exec(setup);
assert.equal((await db.query(`select count(*)::int as n from research.messages`)).rows[0].n,2);
await db.close();
console.log(JSON.stringify({status:'passed',tables:13,views:3,checks:[
  'fresh setup','repeat setup','existing backend insert compatibility','initial response association',
  'chronological turns','raw internal Agent output','KS proposal versus committed state',
  'cross-session KS rejection','private schema permissions','private file bucket','existing rows preserved',
  'participant names and per-submission Evaluator output','no-op revisions excluded'
]}));
