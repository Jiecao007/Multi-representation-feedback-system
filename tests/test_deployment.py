"""Offline behavior checks. No Supabase project or model credentials required."""
import asyncio
import base64
from contextlib import nullcontext
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
from threading import BoundedSemaphore, Event, Lock
from types import SimpleNamespace
import uuid

import httpx
import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import main
from feedback_queue import FeedbackInProgress, FeedbackQueue, FeedbackQueueFull
from recording import RecordingClient, journal, recover_journal, safe_error
from storage import Store
import storage
from fastapi.testclient import TestClient
from pydantic import BaseModel


class FakeStore:
    def __init__(self, directory):
        self.directory = directory
        self.sessions = {}
        self.requests = {}
        self.calls = {}
        self.events = []
        self.artifacts = {}
        self.submissions = []
        self.messages = []
        self.participants = {}
        self.tasks = {}

    def pack(self, value): return deepcopy(value)
    def unpack(self, value): return deepcopy(value)
    def participant(self, pid, name):
        if self.participants.get(pid) is not None:
            return None
        self.participants[pid] = name
        return pid
    def participant_name(self, pid): return self.participants.get(pid)
    def saved_task(self, source_id): return deepcopy(self.tasks.get(source_id))
    def lock(self, sid): return nullcontext()
    def reuse_connection(self): return nullcontext()
    def create_session(self, sid, pid, source):
        self.sessions[sid] = dict(id=sid,participant_id=pid,source_id=source,state=None,browser_case=None,browser_sequence=0)
    def session(self, sid, pid):
        row = self.sessions.get(sid)
        return deepcopy(row) if row and row['participant_id'] == pid else None
    def owns_session(self, sid, pid):
        return self.sessions.get(sid, {}).get('participant_id') == pid
    def browser_version(self, sid, pid):
        row = self.session(sid, pid)
        return (row['state'] or {}).get('version') if row else None
    def feedback_session(self, sid, pid):
        if not self.owns_session(sid, pid):
            return None
        row = self.sessions[sid]
        return deepcopy({key: row.get(key) for key in ('state', 'pending_evaluation')})
    def latest(self, pid):
        rows = [r for r in self.sessions.values() if r['participant_id']==pid and r['state']]
        return {'id':rows[-1]['id']} if rows else None
    def query(self, sql, args=(), *, one=False):
        if sql == 'select 1':
            return [{'result':1}]
        if 'join research.sessions' in sql:
            row = self.requests.get(args[0])
            return deepcopy(row) if row and self.session(row['session_id'],args[1]) else None
        if "status='completed' and kind<>" in sql:
            return [deepcopy(r) for r in self.requests.values() if r['session_id']==args[0] and r['status']=='completed']
        if "kind='transformation'" in sql:
            rows=[deepcopy(r) for r in self.requests.values() if r['session_id']==args[0] and r['kind']=='transformation']
            return rows[0] if rows else None
        if sql.startswith("update research.requests set status='completed'"):
            self.requests[args[1]].update(status='completed',public_reply=args[0].obj)
            return
        raise AssertionError(sql)
    def start_request(self, rid, sid, kind, data):
        self.requests[rid] = dict(id=rid,session_id=sid,kind=kind,input=deepcopy(data),status='running')
        self.messages.append(('student',data.get('message','')))
    def finish_request(self, rid, sid, data, reply, state):
        self.requests[rid].update(status='completed',public_reply=deepcopy(reply))
        self.sessions[sid]['state'] = deepcopy(state)
        self.messages.append(('tutor',reply['content']))
        if data['trigger'] != 'message': self.submissions.append(deepcopy(state['committed']))
    def fail_request(self, rid, error): self.requests[rid].update(status='failed',error=error)
    def save_state(self, sid, state): self.sessions[sid]['state']=deepcopy(state)
    def save_pending(self, sid, pending): self.sessions[sid]['pending_evaluation']=deepcopy(pending)
    def save_browser(self, sid, sequence, case):
        if sequence>self.sessions[sid]['browser_sequence']:
            self.sessions[sid].update(browser_case=deepcopy(case),browser_sequence=sequence)
    def event(self, sid, key, kind, data): self.events.append((sid,key,kind,deepcopy(data)))
    def call(self, record): self.calls[record['id']]=deepcopy(record)
    def artifact(self, rid, name, data): self.artifacts[(rid,name)] = deepcopy(data)
    def archive(self, rid, directory):
        for p in Path(directory).rglob('*.json'):
            if p.name != 'commit.json': self.artifact(rid,p.name,json.loads(p.read_text()))
    def interrupt_old_requests(self):
        for call in self.calls.values():
            if call['status']=='started': call['status']='interrupted'


class Usage:
    input_tokens=12
    output_tokens=8
    def model_dump(self, **kwargs):
        return {'input_tokens':12,'output_tokens':8,'total_tokens':20,'output_tokens_details':{'reasoning_tokens':0}}


class FakeResponse:
    status='completed'
    model='offline-model'
    id='offline-response'
    usage=Usage()
    def __init__(self, parsed): self.output_parsed=parsed
    def model_dump(self, **kwargs):
        return {'status':self.status,'model':self.model,'id':self.id,'usage':self.usage.model_dump(),
                'output_parsed':self.output_parsed.model_dump(mode='json'),
                'not_displayed_by_ui':{'retained':'all-returned-fields'}}


class Delegate:
    supports_fixed_cache=True
    def __init__(self): self.responses=self; self.count=0
    def parse(self, **kwargs):
        self.count+=1
        contract=kwargs['text_format']
        if contract.__name__=='TaskGoal':
            value={'goal':'Explain the signed movements represented on a number line.'}
        elif contract.__name__=='EvaluationResult':
            value={'core_knowledge':['Direction communicates a signed change.'],'highlight':None,'issues_to_address':[]}
        elif contract.__name__=='AnnotatedEvaluationResult':
            context=json.loads(kwargs['input'][0]['content'][0]['text'])
            value={'sub_kcs':[{**group,'status':'demonstrated',
                'checklist':[{**item,'status':'demonstrated','evidence':'Visible on this submission.'} for item in group['checklist']]}
                for group in context['sub_kcs']]}
        elif contract.__name__=='TutorRuntimeTurn':
            context=json.loads(kwargs['input'][0]['content'][0]['text'])
            process=main.core.feedback.interaction_from_context(context)
            stage=process['expected_stage']
            move='invite_dialogue' if stage in {'dialogue','complete'} else 'invite_elaboration_reasoning'
            value={'feedback':{'text_feedback':'What would you like to discuss about your diagram?','visual_feedback':{}},
                   'control':{'stage':stage,'talk_moves':[move]}}
            if kwargs.get('on_text_delta'): kwargs['on_text_delta'](json.dumps(value))
        elif contract.__name__=='Sketch':
            value=main.core.read_payload(main.core.examples()[0])['scene']
        else:
            value={'answer':'visible','internal_note':'returned but not shown'}
        return FakeResponse(contract.model_validate(value))


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('COOKIE_SECRET','a'*64)
    monkeypatch.setenv('APP_ORIGIN','http://testserver')
    monkeypatch.setenv('COOKIE_SECURE','false')
    monkeypatch.delenv('DEMO_ACCESS_CODE',raising=False)
    store=FakeStore(tmp_path)
    delegate=Delegate()
    monkeypatch.setattr(main,'store',store)
    feedback_queue = main.FeedbackQueue(tmp_path, main.run_feedback, workers=8, capacity=64)
    monkeypatch.setattr(main.app.state, 'feedback_queue', feedback_queue, raising=False)
    monkeypatch.setattr(main.core,'client',lambda:delegate)
    main.core.feedback.SESSIONS.clear()
    client=TestClient(main.app)
    sign_in(client)
    yield client,store,delegate
    client.close()
    feedback_queue.close()


def post(client,path,data):
    return client.post(path,json=data,headers={'Origin':'http://testserver'})


def sign_in(client, name='Offline participant', code='', status=303):
    response = client.post('/login', data={'name': name, 'code': code},
                           headers={'Origin': 'http://testserver'}, follow_redirects=False)
    assert response.status_code == status, response.text
    return response


def frames(response):
    assert response.status_code==200,response.text
    result=[json.loads(line) for line in response.text.splitlines()]
    assert result[-1]['event']=='complete',result
    return result[-1]['response']


def initial(client, source='drawedumath-1507569'):
    payload=client.get('/api/examples/'+source).json()
    return {'trigger':'submission','source_id':source,'scene':payload['scene'],'original_scene':payload['scene'],
            'task':payload['question']['text'],'question_image':payload['question']['image'],
            'explanation':'My first explanation.','message':'','goals':[],'edits':[],'_request_id':str(uuid.uuid4())}


def test_task_goal_is_reused_across_independent_submissions(setup):
    client, store, _ = setup
    custom = {'goals': ['Explain why 5 belongs to the solution.']}
    first = frames(post(client, '/api/feedback', {**initial(client), **custom}))
    second = frames(post(client, '/api/feedback', {**initial(client), **custom}))
    assert first['session_id'] != second['session_id']
    assert second['learning_goal'] == first['learning_goal']
    assert first['agents_called'] == ['task_goal', 'evaluation', 'tutor']
    assert second['agents_called'] == ['evaluation', 'tutor']
    goal_calls = [call for call in store.calls.values() if call['role'] == 'task_goal']
    assert len(goal_calls) == 1


@pytest.mark.parametrize('source', ['drawedumath-1507569', 'sketchjudge-ph029-ans-02-reconstructed'])
def test_built_in_task_goal_is_configured(setup, source):
    client, store, _ = setup
    reply = frames(post(client, '/api/feedback', initial(client, source)))
    assert reply['learning_goal'] == main.built_in_example(source)['learning_goal']
    assert reply['agents_called'] == ['evaluation', 'tutor']
    assert any(value.get('status') == 'configured' for (_, name), value in store.artifacts.items()
               if name == 'task_goal_cache.json')


@pytest.mark.parametrize('source', ['drawedumath-1507569', 'sketchjudge-ph029-ans-02-reconstructed'])
def test_default_response_reuses_tutor_opening(setup, source):
    client, store, _ = setup
    opening = main.built_in_example(source)['tutor_opening']['feedback']
    replies = [frames(post(client, '/api/feedback', {**initial(client, source), 'explanation': ''})) for _ in range(2)]
    assert replies[0]['session_id'] != replies[1]['session_id']
    for reply in replies:
        assert reply['agents_called'] == ['evaluation']
        assert reply['content'] == opening['text_feedback']
        assert reply['acknowledgment_ids'] == opening['visual_feedback']['acknowledgment_ids']
        assert reply['visual_delivery'] == 'automatic'
    assert sum(name == 'tutor_opening.json' for _, name in store.artifacts) == 2


def test_changed_drawing_generates_a_new_tutor_opening(setup):
    client, _, _ = setup
    data = initial(client)
    data['explanation'] = ''
    data['scene'] = deepcopy(data['scene'])
    data['scene']['objects'][0]['bbox']['x'] += 1
    reply = frames(post(client, '/api/feedback', data))
    assert reply['agents_called'] == ['evaluation', 'tutor']


@pytest.mark.parametrize('changes', [{'question_image': None}, {'task': 'Explain how the mirror reflects light.'}])
def test_edited_example_regenerates_task_goal(setup, changes):
    client, _, _ = setup
    data = initial(client, 'sketchjudge-ph029-ans-02-reconstructed')
    reply = frames(post(client, '/api/feedback', {**data, 'explanation': '', **changes,
                                                   'learning_goal': 'An untrusted override'}))
    assert reply['agents_called'] == ['task_goal', 'evaluation', 'tutor']
    assert reply['learning_goal'] != 'An untrusted override'


def test_initial_chat_revision_and_server_recovery(setup, caplog):
    client,store,delegate=setup
    data=initial(client)
    first=frames(post(client,'/api/feedback',data))
    sid=first['session_id']
    assert [call['role'] for call in store.calls.values()]==['evaluation','tutor']
    assert all(call['response']['not_displayed_by_ui']['retained']=='all-returned-fields' for call in store.calls.values())
    assert any(name=='session.json' for rid,name in store.artifacts)
    with caplog.at_level(logging.INFO, logger='uvicorn.error'):
        frames(post(client,'/api/feedback',{'trigger':'message','session_id':sid,'message':'Why is direction important?'}))
    chat_call = list(store.calls.values())[-1]
    log_line, = (line for line in caplog.messages if line.startswith('Tutor chat timing:'))
    measurements = dict(item.split('=', 1) for item in log_line.split(': ', 1)[1].split())
    assert int(measurements['tutor_provider_ms']) == int(chat_call['elapsed_seconds'] * 1000)
    assert int(measurements['tutor_provider_ms']) <= int(measurements['feedback_ms'])
    assert measurements['tutor_model'] == chat_call['model']
    assert measurements['tutor_effort'] == chat_call['input']['reasoning']['effort']
    assert measurements['tutor_output_tokens'] == '8'
    assert measurements['tutor_reasoning_tokens'] == '0'
    assert 'Why is direction important?' not in log_line
    assert len(store.submissions)==1
    assert post(client,'/api/begin-revision',{'session_id':sid}).json()['edit_enabled']
    scene=deepcopy(data['scene']);scene['objects'][0]['bbox']['x']+=1
    image=client.get('/api/examples/drawedumath-1507569').json()['original']
    reply=frames(post(client,'/api/feedback',{'trigger':'workspace-complete','session_id':sid,'scene':scene,
                  'submission_image':image,'image_base_drawing_version':first['drawing_version'],
                  'explanation':'My revised explanation.','edits':[],'message':''}))
    assert len(store.submissions)==2
    assert store.submissions[0]['explanation']=='My first explanation.'
    assert store.submissions[1]['explanation']=='My revised explanation.'
    main.core.feedback.SESSIONS.clear() # Restart: source of truth is the store.
    restored=client.get('/api/resume-case').json()
    assert restored['state']['session_id']==sid
    assert len(restored['case']['feedback_turns'])==3
    assert restored['case']['committed_work']['scene']==scene
    assert restored['case']['feedback_turns'][-1]['version']==reply['version']


def test_same_request_replays_without_another_agent_call(setup):
    client,store,delegate=setup
    data=initial(client)
    first=frames(post(client,'/api/feedback',data));count=delegate.count
    again=frames(post(client,'/api/feedback',data))
    assert again==first and delegate.count==count
    assert len(store.sessions)==1


def test_fifty_participants_submit_while_the_workspace_remains_responsive(setup, monkeypatch):
    client, store, delegate = setup
    draft_request = initial(client)
    saved = frames(post(client, '/api/feedback', draft_request))
    draft = {'feedback_session':saved['session_id'], 'feedback_turns':[saved],
             'current_draft':{'explanation':'A draft saved during the burst.'}}
    cookie = 'research_participant=' + client.cookies['research_participant']
    templates = [initial(client), initial(client, 'sketchjudge-ph029-ans-02-reconstructed')]
    release, lock = Event(), Lock()
    active = peak = 0
    original_parse = delegate.parse

    def held_parse(**kwargs):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            assert release.wait(15), 'Timed out waiting for the HTTP load checks'
            return original_parse(**kwargs)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(delegate, 'parse', held_parse)
    queued = main.app.state.feedback_queue.directory

    async def burst():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver',
                                     headers={'Origin':'http://testserver'}) as web:
            submissions = []
            for number in range(50):
                pid, rid = str(uuid.uuid4()), str(uuid.uuid4())
                store.participant(pid, f'Load test {number + 1}')
                credentials = {'Cookie':'research_participant=' + main.sign(pid + '.named')}
                data = {**templates[number % 2], '_request_id':rid, 'explanation':f'Load test answer {number + 1}'}
                submissions.append((pid, credentials, data))
            tasks = [asyncio.create_task(web.post('/api/feedback', headers=headers, json=data))
                     for _, headers, data in submissions]
            try:
                async with asyncio.timeout(10):
                    while len(list(queued.glob('*.json'))) != 50 or active != 8:
                        await asyncio.sleep(0.01)
                    assert (await web.get('/health')).json() == {'status':'ok'}
                    assert (await web.post('/login', data={'name':'Another participant'})).status_code == 303
                    saved_draft = await web.post('/api/browser-case', headers={'Cookie':cookie},
                                                 json={'case':draft, 'sequence':10})
                    assert saved_draft.json() == {'saved':True}
                    _, headers, data = submissions[0]
                    tasks.append(asyncio.create_task(web.post('/api/feedback', headers=headers, json=data)))
            finally:
                release.set()
            responses = await asyncio.wait_for(asyncio.gather(*tasks), timeout=30)
            assert any('"event": "queued"' in response.text for response in responses)
            replies = [frames(response) for response in responses]
            assert replies[-1] == replies[0]
            assert len({reply['session_id'] for reply in replies[:-1]}) == 50
            for (pid, _, data), reply in zip(submissions, replies):
                assert store.sessions[reply['session_id']]['participant_id'] == pid
                assert store.requests[data['_request_id']]['status'] == 'completed'
                roles = [call['role'] for call in store.calls.values() if call['request_id'] == data['_request_id']]
                assert roles == ['evaluation', 'tutor']

    asyncio.run(burst())
    assert peak == 8
    assert not list(queued.glob('*.json'))
    assert store.sessions[saved['session_id']]['browser_case'] == draft


def test_feedback_queue_recovers_pending_jobs_and_reuses_active_requests(tmp_path):
    directory = tmp_path / 'feedback_queue'
    rid, other_rid = str(uuid.uuid4()), str(uuid.uuid4())
    data = {'trigger':'message', 'session_id':'session-one', 'message':'A queued message'}
    journal(directory / f'{rid}.json', {'pid':'owner', 'data':data})
    processing, release = Event(), Event()
    calls = []

    def process(pid, rid, data, emit):
        processing.set()
        assert release.wait(5)
        calls.append((pid, rid, data))
        emit({'event':'complete', 'response':{'content':'Restored reply'}})

    queue = FeedbackQueue(tmp_path, process, workers=1, capacity=1)
    try:
        assert processing.wait(5)
        job = queue.submit('owner', rid, data)
        assert queue.submit('owner', rid, data) is job
        with pytest.raises(ValueError, match='unavailable'):
            queue.submit('another owner', rid, data)
        with pytest.raises(FeedbackInProgress):
            queue.submit('owner', other_rid, data)
        with pytest.raises(FeedbackQueueFull):
            queue.submit('another owner', other_rid, data)

        async def disconnect_and_reattach():
            stream = job.events()
            assert await anext(stream) == {'event':'processing'}
            await stream.aclose()
            release.set()
            return [event async for event in job.events()]

        events = asyncio.run(disconnect_and_reattach())
        assert events[-1] == {'event':'complete', 'response':{'content':'Restored reply'}}
        assert calls == [('owner', rid, data)]
        assert not list(directory.glob('*.json'))
    finally:
        release.set()
        queue.close()


def test_uploaded_drawing_records_transformation_and_ownership(setup,monkeypatch):
    client,store,delegate=setup
    monkeypatch.setattr(main.core,'PROFILE','full')
    image=main.core.read_payload(main.core.examples()[0])['original']
    response=post(client,'/api/reconstruct',{'image':image,'task':'Show a signed movement.'})
    assert response.status_code==202,response.text
    sid=response.json()['id']
    job=client.get('/api/jobs/'+sid).json()
    assert job['status']=='completed',job
    assert next(iter(store.calls.values()))['role']=='transformation'
    assert main.source_payload(sid,store.sessions[sid]['participant_id'])['original']==image
    stranger=TestClient(main.app)
    sign_in(stranger)
    assert stranger.get('/api/jobs/'+sid).status_code==400
    stranger.close()


def test_other_participant_cannot_read_or_modify_session(setup):
    client,store,delegate=setup
    sid=frames(post(client,'/api/feedback',initial(client)))['session_id']
    stranger=TestClient(main.app)
    sign_in(stranger)
    assert stranger.get('/api/resume-case').status_code==204
    response=post(stranger,'/api/begin-revision',{'session_id':sid})
    assert response.status_code==400
    stranger.close()


def test_origin_private_reference_and_path_protection(setup):
    client,store,delegate=setup
    assert client.post('/api/feedback',json={}).status_code==403
    assert post(client,'/api/feedback',{'scene':{'$image':{'path':'someone-else'}}}).status_code==400
    assert client.get('/.env').status_code==404
    assert client.get('/runtime_manifest.json').status_code==404


def test_browser_draft_and_events_are_separate_from_committed_revision(setup):
    client,store,delegate=setup
    data=initial(client);reply=frames(post(client,'/api/feedback',data));sid=reply['session_id']
    row=store.sessions[sid];bundle=main.recovery_bundle(row,row['participant_id'])
    case=bundle['case'];case['current_draft']=deepcopy(case['current_draft'])
    case['current_draft']['explanation']='Unsaved-to-tutor private draft.'
    case['current_draft']['edits']=[{'kind':'move','id':'o1','at':'2026-11-17T00:00:00Z'}]
    assert post(client,'/api/browser-case',{'case':case,'sequence':10}).json()['saved']
    assert store.sessions[sid]['state']['committed']['explanation']=='My first explanation.'
    assert client.get('/api/resume-case').json()['case']['current_draft']['explanation']=='Unsaved-to-tutor private draft.'
    assert any(e[2]=='edit' for e in store.events)
    old=deepcopy(case);old['current_draft']['explanation']='Older draft'
    post(client,'/api/browser-case',{'case':old,'sequence':9})
    assert store.sessions[sid]['browser_case']['current_draft']['explanation']!='Older draft'


def test_access_code_cookie_and_tampering(setup,monkeypatch):
    client,store,delegate=setup
    post(client,'/logout',{})
    monkeypatch.setenv('DEMO_ACCESS_CODE','demo-code')
    assert client.get('/api/examples').status_code==401
    assert 'Access code' in client.get('/').text
    sign_in(client, code='wrong', status=403)
    sign_in(client, code='demo-code')
    assert client.get('/api/examples').status_code==200
    token=client.cookies.get('research_participant')
    assert main.identity(token)
    assert not main.identity(token[:-1]+('0' if token[-1]!='0' else '1'))


def test_native_login_and_logout_forms_keep_same_origin(setup):
    client, store, _ = setup
    assert client.get('/').headers['referrer-policy'] == 'same-origin'
    assert post(client, '/logout', {}).status_code == 200
    for path in ('/', '/login'):
        assert 'Your name' in client.get(path).text
        assert client.get(path).headers['referrer-policy'] == 'same-origin'
    before = dict(store.participants)
    for untrusted in ('null', 'https://other.example'):
        rejected = client.post('/login', data={'name': 'Untrusted'}, headers={'Origin': untrusted})
        assert rejected.status_code == 403
    assert store.participants == before
    sign_in(client, name='Same-origin participant')
    assert client.get('/api/examples').status_code == 200


def test_name_login_legacy_upgrade_resume_and_same_name_isolation(setup):
    client, store, _ = setup
    post(client, '/logout', {})
    assert client.get('/api/examples').status_code == 401
    assert 'Your name' in client.get('/').text
    sign_in(client, name='  ', status=400)
    legacy = str(uuid.uuid4())
    store.participants[legacy] = None
    client.cookies.set('research_participant', main.sign(legacy), domain='testserver.local', path='/')
    assert client.get('/api/resume-case').status_code == 401
    response = sign_in(client, name='  李  佳  ')
    assert 'HttpOnly' in response.headers['set-cookie']
    assert store.participants[legacy] == '李 佳'
    assert main.identity(client.cookies.get('research_participant')) == legacy
    sid = frames(post(client, '/api/feedback', initial(client)))['session_id']
    assert client.get('/api/resume-case').json()['state']['session_id'] == sid
    assert store.sessions[sid]['participant_id'] == legacy
    other = TestClient(main.app)
    try:
        # The same name in another browser creates a different participant.
        sign_in(other, name='李 佳')
        assert other.get('/api/resume-case').status_code == 204
    finally:
        other.close()
    post(client, '/logout', {})
    assert client.get('/api/resume-case').status_code == 401


def test_sign_in_opens_chooser_for_new_and_returning_participants(setup):
    client, store, _ = setup
    pid = main.identity(client.cookies.get('research_participant'))
    assert 'Your name' in client.get('/').text
    assert 'value="Offline participant"' in client.get('/login').text
    assert 'id="continueLastSession" hidden' in client.get('/workspace').text
    sid = frames(post(client, '/api/feedback', initial(client)))['session_id']

    assert 'Your name' in client.get('/').text
    location = sign_in(client).headers['location']
    assert location == '/workspace'
    chooser = client.get(location).text
    assert 'Choose an example' in chooser
    assert 'id="continueLastSession" type="button"' in chooser
    assert 'id="feedbackScreen" class="feedback-screen" hidden' in chooser
    assert main.identity(client.cookies.get('research_participant')) == pid
    assert list(store.sessions) == [sid]
    assert client.get('/api/resume-case').json()['state']['session_id'] == sid
    sign_in(client, name='Different participant', status=400)
    assert main.identity(client.cookies.get('research_participant')) == pid

    post(client, '/logout', {})
    assert 'Your name' in client.get('/workspace').text


def test_exact_session_and_retired_example_remain_recoverable(setup, monkeypatch):
    client, store, _ = setup
    source = 'drawedumath-1507569'
    payload = client.get('/api/examples/'+source).json()
    first, second = [frames(post(client, '/api/feedback', initial(client)))['session_id'] for _ in range(2)]
    store.tasks[source] = payload
    catalogue = [entry for entry in main.built_in_examples() if entry['id'] != source]
    monkeypatch.setattr(main, 'built_in_examples', lambda: catalogue)
    assert client.get('/api/examples/'+source).status_code == 404
    assert client.get('/api/resume-case').json()['state']['session_id'] == second
    restored = client.get('/api/resume-case', params={'session_id':first}).json()
    assert restored['state']['session_id'] == first
    assert restored['payload'] == payload

    stranger = TestClient(main.app)
    try:
        sign_in(stranger)
        assert stranger.get('/api/resume-case', params={'session_id':first}).status_code == 404
    finally:
        stranger.close()


def test_annotated_evaluation_uses_current_image_and_restores_rubric(setup):
    client, store, _ = setup
    data = initial(client)
    payload = client.get('/api/examples/drawedumath-1507569').json()
    first = frames(post(client, '/api/feedback', data))
    sid = first['session_id']
    assert first['evaluation'] == first['learner_model']
    assert client.get('/api/resume-case').json()['state']['sub_kcs'] == payload['sub_kcs']
    assert post(client, '/api/begin-revision', {'session_id': sid}).json()['edit_enabled']
    scene = deepcopy(data['scene'])
    scene['objects'][0]['bbox']['x'] += 1
    image = main.core.read_payload(main.core.examples()[0])['original']
    updated = frames(post(client, '/api/feedback', {'trigger':'workspace-complete','session_id':sid,
        'scene':scene, 'explanation':'My revised explanation.', 'submission_image':image,
        'image_base_drawing_version':first['drawing_version']}))
    calls = [record for record in store.calls.values() if record['role'] == 'evaluation']
    assert len(calls) == 2
    assert updated['submission_version'] == 2
    assert updated['evaluation'] == calls[-1]['parsed_output']
    assert store.sessions[sid]['state']['evaluation_image'] == image
    assert client.get('/submission_image.js').status_code == 200


class Reply(BaseModel):
    answer:str
    internal_note:str


def options():
    return dict(model='offline-model',instructions='Prompt retained',input=[{'role':'user','content':'evidence'}],
                reasoning={'effort':'low'},max_output_tokens=20,store=False,text_format=Reply)


def test_recorder_refuses_unrecordable_paid_call(tmp_path):
    store=FakeStore(tmp_path);delegate=Delegate()
    def fail(record): raise RuntimeError('Database offline')
    store.call=fail
    with pytest.raises(RuntimeError): RecordingClient(delegate,store,'sid','rid').parse(**options())
    assert delegate.count==0


def test_post_generation_failure_recovers_without_model_retry(tmp_path):
    store=FakeStore(tmp_path);delegate=Delegate();original=store.call
    def fail(record):
        if record['status']=='completed': raise RuntimeError('Database interrupted after model reply')
        original(record)
    store.call=fail
    with pytest.raises(RuntimeError): RecordingClient(delegate,store,'sid','rid').parse(**options())
    assert delegate.count==1 and list((tmp_path/'call_journal').glob('*.json'))
    store.call=original;recover_journal(store)
    assert delegate.count==1
    record=next(iter(store.calls.values()))
    assert record['status']=='completed'
    assert record['parsed_output']['internal_note']=='returned but not shown'
    assert not list((tmp_path/'call_journal').glob('*.json'))


def test_failed_call_keeps_error_and_original_input(tmp_path,monkeypatch):
    store=FakeStore(tmp_path);delegate=Delegate()
    monkeypatch.setenv('OPENAI_API_KEY','key-to-redact')
    def fail(**kwargs): raise ValueError('provider failure key-to-redact')
    delegate.parse=fail
    with pytest.raises(ValueError): RecordingClient(delegate,store,'sid','rid').parse(**options())
    record=next(iter(store.calls.values()))
    assert record['status']=='failed' and record['input']['instructions']=='Prompt retained'
    assert 'key-to-redact' not in json.dumps(record['error'])


def test_image_storage_roundtrip_and_deduplication(tmp_path):
    store=Store.__new__(Store);store.url='https://test.supabase.co';store.bucket='research-files'
    files={};objects={};uploads=[];lookups=[];downloads=[]
    def query(sql,args=(),**kwargs):
        if sql.startswith('select'):
            lookups.append(args[0])
            return files.get(args[0])
        files[args[0]]={'path':args[0]}
    def transport(request):
        path=request.url.path.split('research-files/')[1]
        if request.method=='POST': objects[path]=request.content;uploads.append(path);return httpx.Response(200)
        downloads.append(path)
        return httpx.Response(200,content=objects[path])
    store.query=query;store.http=httpx.Client(transport=httpx.MockTransport(transport))
    image='data:image/png;base64,aW1hZ2U='
    value={'drawing':image,'nested':[image,{'text':'unchanged'}]}
    packed=store.pack(value)
    assert len(lookups)==len(uploads)==1 and 'aW1hZ2U=' not in json.dumps(packed)
    assert store.unpack(packed)==value
    assert len(downloads)==1
    store.http.close()


def test_feedback_storage_reuses_lock_connection_and_batches_archive(tmp_path, monkeypatch):
    store = Store.__new__(Store)
    store.dsn = 'test'
    store._active_connection = ContextVar('test_active_connection', default=None)
    store._connection_slots = BoundedSemaphore(1)
    connections = []
    calls = []

    class Connection:
        closed = False
        def execute(self, sql, args):
            calls.append((sql.strip().split()[1], args))
            return SimpleNamespace(description=True, fetchone=lambda: {'acquired': True})
        def transaction(self):
            calls.append(('transaction',))
            return nullcontext()
        def cursor(self):
            def executemany(sql, rows):
                calls.append(('batch', [(rid, name, data.obj) for rid, name, data in rows]))
            return nullcontext(SimpleNamespace(executemany=executemany))

    def connect(*args, **kwargs):
        assert kwargs['autocommit']
        connection = Connection()
        connections.append(connection)
        return nullcontext(connection)

    monkeypatch.setattr(storage.psycopg, 'connect', connect)
    (tmp_path/'tutor.prompt.md').write_text('A prompt')
    (tmp_path/'performance.json').write_text('{"calls":1}')
    (tmp_path/'commit.json').write_text('{}')
    (tmp_path/'screenshot.png').write_bytes(b'image')
    with pytest.raises(RuntimeError, match='test rollback'):
        with store.reuse_connection():
            store.query('select prior_request', ('request',), one=True)
            assert store.owns_session('session', 'participant')
            with store.lock('session'):
                store.archive('request', tmp_path)
                assert len(connections) == 1
                raise RuntimeError('test rollback')
    assert ('batch', [('request', 'performance.json', {'calls': 1}),
                      ('request', 'tutor.prompt.md', 'A prompt')]) in calls
    assert calls[-1] == ('pg_advisory_unlock(hashtextextended(%s,0))', ('session',))
    store.owns_session('session', 'participant')
    assert len(connections) == 2


def test_feedback_load_keeps_unused_response_images_as_private_references():
    def image(path):
        return {'$image': {'path': path, 'header': 'data:image/png;base64'}}

    store = Store.__new__(Store)
    store.url, store.bucket = 'https://test.supabase.co', 'research-files'
    stored = {'state': {'question_image': image('images/task'),
                        'student_image': image('images/original'),
                        'evaluation_image': image('images/revision')},
              'pending_evaluation': None}
    store.query = lambda *args, **kwargs: deepcopy(stored)
    downloads = []

    def download(request):
        downloads.append(request.url.path.rsplit('/', 1)[-1])
        return httpx.Response(200, content=b'fixture')

    with httpx.Client(transport=httpx.MockTransport(download)) as http:
        store.http = http
        state = store.feedback_session('session', 'participant')['state']
        assert downloads == ['task']
        assert state['question_image'] == 'data:image/png;base64,Zml4dHVyZQ=='
        assert state['student_image'] == stored['state']['student_image']
        assert state['evaluation_image'] == stored['state']['evaluation_image']
        assert store.pack(state)['evaluation_image'] == stored['state']['evaluation_image']
        restored = store.session('session', 'participant')['state']
        assert downloads == ['task', 'task', 'original', 'revision']
        assert all(isinstance(value, str) for value in restored.values())


def test_portable_examples_and_unmodified_teaching_prompts(setup, monkeypatch):
    client, store, _ = setup
    monkeypatch.setattr(main.core, 'ARTIFACTS', store.directory)
    cached = store.directory / 'upload_legacy_cache'
    cached.mkdir()
    (cached / 'payload.json').write_text(json.dumps({'scene': {'title': 'An earlier upload'}}))
    entries=main.built_in_examples()
    expected={'drawedumath-1507569':'1507569','sketchjudge-ph029-ans-02-reconstructed':'PH_029'}
    for retired in ('drawedumath-1228910', 'sketchjudge-ph007', 'sketchjudge-ph029-ans-02'):
        assert client.get('/api/examples/'+retired).status_code==404
        assert not (main.RUNTIME/'examples'/retired).exists()
    assert [e['id'] for e in entries]==list(expected)
    assert [e['id'] for e in client.get('/api/examples').json()]==list(expected)
    assert client.get('/api/examples/math-number-line').status_code==404
    assert client.get('/api/examples/upload_legacy_cache').status_code==404
    manifest=json.loads((HERE/'runtime_manifest.json').read_text())
    assert manifest['examples']==list(expected)
    for entry in entries:
        response=client.get('/api/examples/'+entry['id'])
        assert response.status_code==200
        payload=response.json()
        assert payload['original'].startswith('data:image/') and payload['scene']['objects']
        assert payload['question']['id']==expected[entry['id']] and payload['sub_kcs']
        assert not Path(payload['record']['original_path']).is_absolute()
        if payload['question']['id'] == 'PH_029':
            # Pin the exact starting scene and original images shared by the five archived profiles.
            scene = json.dumps(payload['scene'], sort_keys=True, ensure_ascii=False, separators=(',', ':'))
            assert hashlib.sha256(scene.encode()).hexdigest() == '30216918d92d65e2be5be6cb44f3a3ffb83b1ea9fc3fd86fb1496f7b83f0d84e'
            student_image = base64.b64decode(payload['original'].split(',', 1)[1])
            question_image = base64.b64decode(payload['question']['image'].split(',', 1)[1])
            assert hashlib.sha256(student_image).hexdigest() == 'c6cc21a95bfcaec91b642b3de4fb8e8b453d9c17038fee340ff1024d47f5bb62'
            assert hashlib.sha256(question_image).hexdigest() == '71f501c361069bc13636006511492bb2a2deab91c46311cc1d0b748b9eafbd2e'
    assert not (main.RUNTIME/'simulated_students').exists()
    for name,digest in manifest['source_sha256'].items():
        if name.startswith('prompts/'):
            assert hashlib.sha256((main.RUNTIME/name).read_bytes()).hexdigest()==digest
