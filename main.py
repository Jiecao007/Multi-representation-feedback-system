"""Same-origin Render app; teaching behavior comes from the pinned runtime."""
import base64
from contextlib import asynccontextmanager
from copy import deepcopy
import hashlib
import hmac
from html import escape
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time
import unicodedata
import uuid
from urllib.parse import parse_qs

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / '.env', override=False, interpolate=False)
RUNTIME = HERE / 'runtime/experiments/open_ended_sketch'
sys.path[:0] = [str(RUNTIME / 'app'), str(RUNTIME)]
import server as core
from feedback_queue import FeedbackInProgress, FeedbackQueue, FeedbackQueueFull
from recording import RecordingClient, recover_journal, safe_error, journal
from storage import Store, BusyError

store = None
FEEDBACK_WORKERS = int(os.getenv('FEEDBACK_WORKERS', '8'))
FEEDBACK_CAPACITY = int(os.getenv('FEEDBACK_CAPACITY', '64'))
DB_CONNECTION_LIMIT = int(os.getenv('DB_CONNECTION_LIMIT', '12'))
feedback_log = logging.getLogger('uvicorn.error')
TUTOR_CONCEPTUAL_EFFORT = os.getenv('TUTOR_CONCEPTUAL_EFFORT', 'none')
STATIC = {'index.html','style.css','app.js','case_export.js','geometry.js','workflow.js','editor.js',
          'catalog.json','mechanism.js','feedback_stream.js','submission_image.js','avatars/tutor.svg','avatars/student.svg'}


@asynccontextmanager
async def lifespan(app):
    global store
    if len(os.environ.get('COOKIE_SECRET', '')) < 32:
        raise RuntimeError('Set COOKIE_SECRET to at least 32 random characters.')
    if not 1 <= FEEDBACK_WORKERS <= FEEDBACK_CAPACITY or FEEDBACK_WORKERS >= DB_CONNECTION_LIMIT:
        raise RuntimeError('Set FEEDBACK_WORKERS within FEEDBACK_CAPACITY and leave database connections for web requests.')
    store = Store(connection_limit=DB_CONNECTION_LIMIT)
    store.query('select display_name from research.learner_models limit 0')
    core.ARTIFACTS = store.directory / 'runtime_cache'
    core.ARTIFACTS.mkdir(exist_ok=True)
    recover_journal(store)
    for path in (store.directory / 'requests').glob('*/commit.json'):
        if not path.with_suffix('.synced').exists():
            commit = json.loads(path.read_text())
            store.archive(commit['rid'], path.parent)
            store.finish_request(commit['rid'], commit['sid'], commit['data'], commit['reply'], commit['state'])
            path.with_suffix('.synced').touch()
    manifest = json.loads((HERE / 'runtime_manifest.json').read_text())
    for entry in built_in_examples():
        store.task(entry, example_payload(entry), manifest)
    app.state.feedback_queue = FeedbackQueue(store.directory, run_feedback,
                                             workers=FEEDBACK_WORKERS, capacity=FEEDBACK_CAPACITY)
    try:
        yield
    finally:
        await run_in_threadpool(app.state.feedback_queue.close)
        store.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def sign(value):
    return value + '.' + hmac.new(os.environ['COOKIE_SECRET'].encode(), value.encode(), hashlib.sha256).hexdigest()


def identity(token, *, legacy=False):
    if not token or '.' not in token:
        return None
    value, _ = token.rsplit('.', 1)
    if not hmac.compare_digest(sign(value).encode(), token.encode()):
        return None
    suffix = '' if legacy else '.named'
    if not value.endswith(suffix):
        return None
    pid = value.removesuffix(suffix) if suffix else value
    try:
        return str(uuid.UUID(pid))
    except ValueError:
        return None


def set_cookie(response, pid):
    response.set_cookie('research_participant', sign(pid + '.named'), httponly=True, samesite='lax',
                        secure=os.getenv('COOKIE_SECURE', 'true').lower() == 'true', max_age=60*60*24*90)


def login_response(*, error='', name='', signed_in=False, status=200):
    code = ('<label for="access-code">Access code</label>'
            '<input id="access-code" name="code" type="password" required>') if os.getenv('DEMO_ACCESS_CODE') else ''
    markup = (HERE / 'login.html').read_text().replace('<!-- ACCESS_CODE -->', code)
    markup = markup.replace('<!-- ERROR -->', f'<p role="alert">{escape(error)}</p>' if error else '')
    markup = markup.replace('<!-- SIGN_OUT -->', '<form method="post" action="/logout">'
                            '<button type="submit">Sign out to enter a different name</button></form>' if signed_in else '')
    return HTMLResponse(markup.replace('value=""', f'value="{escape(name)}"'), status_code=status)


@app.middleware('http')
async def guard(request, call_next):
    if request.method == 'POST':
        origin = os.getenv('APP_ORIGIN') or os.getenv('RENDER_EXTERNAL_URL', '')
        if not origin or request.headers.get('origin') != origin.rstrip('/'):
            return JSONResponse({'error':'This request must come from the application page.'}, status_code=403)
        try:
            if int(request.headers.get('content-length', '0')) > core.MAX_BODY:
                return JSONResponse({'error':'Request too large.'}, status_code=413)
        except ValueError:
            return JSONResponse({'error':'Invalid request length.'}, status_code=400)
    pid = identity(request.cookies.get('research_participant'))
    request.state.pid = pid
    if not pid and request.url.path not in {'/','/health','/login','/logout','/style.css'}:
        response = (RedirectResponse('/', status_code=303) if request.url.path in {'/workspace','/index.html'} else
                    JSONResponse({'error':'Enter your name on the home page to continue.'}, status_code=401))
    else:
        response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    # Native form posts need the browser to send the same-origin Origin header.
    response.headers['Referrer-Policy'] = 'same-origin'
    response.headers['Content-Security-Policy'] = "default-src 'self'; img-src 'self' data: blob:; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    return response


@app.get('/health')
def health():
    store.query('select 1')
    return {'status':'ok'}


@app.get('/')
@app.get('/login')
def login_page(request: Request):
    pid = request.state.pid
    name = store.participant_name(pid) if pid else None
    return login_response(name=name or '', signed_in=bool(pid))


@app.post('/login')
async def login(request: Request):
    signed_in = bool(request.state.pid)
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 8192:
            return login_response(error='The sign-in form is too large.', signed_in=signed_in, status=413)
    try:
        values = parse_qs(raw.decode(), encoding='utf-8', errors='strict', max_num_fields=10)
    except ValueError:
        return login_response(error='Enter your name again and try to continue.', signed_in=signed_in, status=400)
    name = ' '.join(values.get('name', [''])[0].split())
    if not 1 <= len(name) <= 120 or any(unicodedata.category(char) == 'Cc' for char in name):
        return login_response(error='Enter a name of up to 120 characters.', signed_in=signed_in, status=400)
    code = os.getenv('DEMO_ACCESS_CODE', '')
    if code and not hmac.compare_digest(values.get('code', [''])[0].encode(), code.encode()):
        return login_response(error='Access code not recognized.', name=name, signed_in=signed_in, status=403)
    legacy_id = identity(request.cookies.get('research_participant'), legacy=True)
    try:
        if signed_in:
            existing = await run_in_threadpool(store.participant_name, request.state.pid)
            if existing:
                if existing == name:
                    return RedirectResponse('/workspace', status_code=303)
                return login_response(error='Use your saved name or sign out to enter a different name.',
                                      name=existing, signed_in=True, status=400)
        pid = await run_in_threadpool(store.participant, legacy_id or str(uuid.uuid4()), name)
        if pid is None:
            pid = await run_in_threadpool(store.participant, str(uuid.uuid4()), name)
    except Exception:
        return login_response(error='Your name could not be saved. Please try again.', name=name, signed_in=signed_in, status=503)
    response = RedirectResponse('/workspace', status_code=303)
    set_cookie(response, pid)
    return response


@app.post('/logout')
def logout():
    response = RedirectResponse('/', status_code=303)
    response.delete_cookie('research_participant')
    return response


async def body(request):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > core.MAX_BODY:
            raise ValueError('Request too large.')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('JSON object required.')
    def reserved(value):
        if isinstance(value, dict):
            return '$image' in value or any(reserved(v) for v in value.values())
        return isinstance(value, list) and any(reserved(v) for v in value)
    if reserved(data):
        raise ValueError('Private file references cannot be supplied by a client.')
    # Never trust the internal runtime control field from an HTTP client.
    data.pop('_server_session_id', None)
    return data


@app.exception_handler(ValueError)
async def invalid(request, exc):
    return JSONResponse({'error':str(exc)[:240]}, status_code=400)


@app.exception_handler(Exception)
async def unexpected(request, exc):
    return JSONResponse({'error':'The service could not save or complete this request. Your previous submitted work is preserved.'}, status_code=503)


def owned(sid, pid):
    row = store.session(sid, pid)
    if not row:
        raise ValueError('This session is unavailable.')
    return row


def built_in_examples():
    return json.loads((RUNTIME / 'app/examples.json').read_text(encoding='utf-8'))


def built_in_example(source):
    return next((entry for entry in built_in_examples() if entry['id'] == source), None)


def example_payload(entry):
    payload = core.read_payload({**entry, 'title': entry.get('scene_title', entry['title'])})
    if 'sub_kcs' in entry:
        payload['sub_kcs'] = entry['sub_kcs']
    return payload


def source_payload(source, pid):
    entry = built_in_example(source)
    if entry:
        return example_payload(entry)
    owned(source, pid)
    row = store.query("select public_reply from research.requests where session_id=%s and kind='transformation' and status='completed'", (source,), one=True)
    if not row:
        raise ValueError('The drawing is unavailable.')
    return store.unpack(row['public_reply'])['payload']


@app.get('/api/examples')
def examples():
    return [{'id':e['id'], 'title':e['title']} for e in built_in_examples()]


@app.get('/api/examples/{source}')
def example(source: str, request: Request):
    try:
        return source_payload(source, request.state.pid)
    except ValueError:
        return JSONResponse({'error':'The drawing is unavailable.'}, status_code=404)


@app.get('/api/cost-policy')
def cost_policy():
    return {'enabled':False, 'provider':core.API_PROVIDER, 'models':{
        'tutor':core.FAST_DIALOGUE_MODEL, 'evaluation':core.EVALUATION_MODEL, 'task_goal':core.TASK_GOAL_MODEL}}


def prior_request(rid, pid):
    row = store.query('''select r.* from research.requests r join research.sessions s on s.id=r.session_id
                         where r.id=%s and s.participant_id=%s''', (rid, pid), one=True)
    if not row:
        return None
    if row['status'] == 'completed':
        return store.unpack(row['public_reply'])
    raise ValueError('This request has already been recorded (' + row['status'] + '). Reload to restore saved work; it has not been sent to a model again.')


def run_feedback(pid, rid, data, emit):
    request_started = time.perf_counter()
    try:
        with store.reuse_connection():
            _process_feedback(pid, rid, data, emit, request_started)
    except Exception:
        emit({'event':'error','error':'The feedback service could not load your session. Please try again.'})


def _process_feedback(pid, rid, data, emit, request_started):
    sid = None
    started = False
    configured_task_goal = None
    configured_tutor_opening = None
    try:
        replay = prior_request(rid, pid)
        if replay is not None:
            emit({'event':'complete','response':replay})
            return
        if data.get('trigger') == 'submission':
            source_id = data.get('source_id', '')
            entry = built_in_example(source_id)
            source = example_payload(entry) if entry else source_payload(source_id, pid)
            question = source.get('question') or {}
            question_image = (core.decode_question_image(data) if 'question_image' in data else question.get('image'))
            student_image = source.get('original')
            same_task = isinstance(data.get('task'), str) and data['task'].split() == question.get('text', '').split()
            if same_task:
                if 'sub_kcs' in source and 'sub_kcs' not in data:
                    data['sub_kcs'] = source['sub_kcs']
                if entry and question_image == question.get('image'):
                    configured_task_goal = entry.get('learning_goal')
                    original = source['scene']
                    if (data.get('scene') == original and data.get('original_scene', original) == original
                            and data.get('sub_kcs') == source.get('sub_kcs')
                            and not data.get('edits') and not data.get('selected_id')):
                        configured_tutor_opening = entry.get('tutor_opening')
            sid = 'feedback_' + uuid.uuid4().hex
            store.create_session(sid, pid, data['source_id'])
            data['_server_session_id'] = sid
        else:
            sid = data.get('session_id', '')
            if not store.owns_session(sid, pid):
                raise ValueError('This session is unavailable.')
            question_image = student_image = None
        with store.lock(sid):
            previous = store.feedback_session(sid, pid)
            if previous is None:
                raise ValueError('This session is unavailable.')
            if data.get('trigger') in {'revision', 'workspace-complete'}:
                if 'submission_image' in data or (previous['state'] or {}).get('sub_kcs'):
                    if type(data.get('image_base_drawing_version')) is not int:
                        raise ValueError('The submitted drawing image has no version. Please refresh and retry.')
                    student_image = core.decode_question_image({'question_image': data.get('submission_image')})
                    if student_image is None:
                        raise ValueError('A current drawing image is required to review these changes.')
            store.start_request(rid, sid, data.get('trigger','unknown'), data)
            started = True
            with core.feedback.GUARD:
                core.feedback.SESSIONS[sid] = {'lock':threading.Lock(), 'state':previous['state']}
                if previous.get('pending_evaluation'):
                    core.feedback.SESSIONS[sid]['pending_evaluation'] = previous['pending_evaluation']
            work = store.directory / 'requests' / rid
            work.mkdir(parents=True, exist_ok=True)
            client = RecordingClient(core.client(), store, sid, rid)
            archived = False
            try:
                agents_started = time.perf_counter()
                reply = core.feedback.handle(data, client=client, artifact_root=work, model=core.EVALUATION_MODEL,
                    question_image=question_image, student_image=student_image,
                    dialogue_model=core.DIALOGUE_MODEL, dialogue_effort=core.DIALOGUE_EFFORT,
                    fast_dialogue_model=core.FAST_DIALOGUE_MODEL, fast_dialogue_effort=core.FAST_DIALOGUE_EFFORT,
                    tutor_conceptual_effort=TUTOR_CONCEPTUAL_EFFORT,
                    task_goal_model=core.TASK_GOAL_MODEL, task_goal_cache_root=store.directory / 'runtime_cache',
                    configured_task_goal=configured_task_goal,
                    configured_tutor_opening=configured_tutor_opening,
                    engaging_voice=True,
                    on_tutor_text=lambda text: emit({'event':'preview','text':text}))
                persistence_started = time.perf_counter()
                state = deepcopy(core.feedback.SESSIONS[sid]['state'])
                # Disk journal precedes DB transaction and delivery. Recovery
                # replays storage operations, never model generations.
                journal(work / 'commit.json', {'rid':rid,'sid':sid,'data':data,'reply':reply,'state':state})
                store.archive(rid, work)
                archived = True
                store.finish_request(rid, sid, data, reply, state)
                (work / 'commit.synced').touch()
                emit({'event':'complete','response':reply})
                if data.get('trigger') == 'message':
                    timing = ((agents_started - request_started) * 1000,
                              (persistence_started - agents_started) * 1000,
                              (time.perf_counter() - persistence_started) * 1000)
                    metrics = client.tutor_metrics
                    if metrics is None:
                        feedback_log.info('Tutor chat timing: prepare_ms=%d feedback_ms=%d persist_ms=%d', *timing)
                    else:
                        feedback_log.info('Tutor chat timing: prepare_ms=%d feedback_ms=%d persist_ms=%d '
                                          'tutor_model=%s tutor_effort=%s tutor_provider_ms=%d '
                                          'tutor_output_tokens=%s tutor_reasoning_tokens=%s', *timing,
                                          metrics['model'], metrics['effort'], metrics['provider_ms'],
                                          metrics['output_tokens'], metrics['reasoning_tokens'])
            finally:
                try:
                    if not archived:
                        store.archive(rid, work)
                        entry = core.feedback.SESSIONS.get(sid)
                        if entry and entry.get('pending_evaluation'):
                            store.save_pending(sid, entry['pending_evaluation'])
                finally:
                    with core.feedback.GUARD:
                        core.feedback.SESSIONS.pop(sid, None)
    except Exception as exc:
        if started:
            try:
                store.fail_request(rid, safe_error(exc))
            except Exception:
                pass  # Persistent disk journal remains for the next startup.
        emit({'event':'error', 'may_retry':isinstance(exc, ValueError),
              'error':str(exc) if isinstance(exc, (ValueError, BusyError)) else 'Feedback could not finish. Reload to restore saved work before retrying.'})


@app.post('/api/feedback')
async def feedback(request: Request):
    data = await body(request)
    rid = str(uuid.UUID(data.pop('_request_id', str(uuid.uuid4()))))
    try:
        job = await run_in_threadpool(request.app.state.feedback_queue.submit, request.state.pid, rid, data)
    except FeedbackQueueFull as exc:
        return JSONResponse({'error':str(exc)}, status_code=503, headers={'Retry-After':'10'})
    except FeedbackInProgress as exc:
        return JSONResponse({'error':str(exc)}, status_code=409)

    async def stream():
        async for event in job.events():
            yield json.dumps(event, ensure_ascii=False) + '\n'

    return StreamingResponse(stream(), media_type='application/x-ndjson', headers={'X-Accel-Buffering':'no'})


@app.post('/api/{action}-revision')
async def revision(action: str, request: Request):
    if action not in {'begin','end'}:
        raise ValueError('Unknown action.')
    data = await body(request)
    def execute():
        sid = data.get('session_id', '')
        with store.lock(sid):
            row = owned(sid, request.state.pid)
            state = row['state']
            state.update(edit_enabled=action == 'begin', awaiting_revision_reason=False)
            store.save_state(sid, state)
            store.event(sid, str(uuid.uuid4()), action + '-revision', {'drawing_version':state['drawing_version']})
            return {'session_id':sid, 'edit_enabled':state['edit_enabled'], 'awaiting_revision_reason':False}
    return await run_in_threadpool(execute)


@app.post('/api/browser-case')
async def browser_case(request: Request):
    try:
        data = await body(request)
    except ClientDisconnect:
        return Response(status_code=400)
    def save():
        case = data['case']
        sid = case.get('feedback_session', '')
        with store.reuse_connection():
            version = store.browser_version(sid, request.state.pid)
            if version is None:
                raise ValueError('This session is unavailable.')
            # Client snapshots never roll the authoritative backend state backward.
            if (case.get('feedback_turns') or [{}])[-1].get('version') != version:
                return {'saved':False, 'reason':'stale browser version'}
            store.save_browser(sid, int(data['sequence']), case)
            for event in case.get('current_draft', {}).get('edits', []):
                key = hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()
                store.event(sid, key, 'edit', event)
            for entry in case.get('interaction_log', []):
                key = hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()
                store.event(sid, key, 'browser-interaction', entry)
        return {'saved':True}
    return await run_in_threadpool(save)


def recovery_bundle(row, pid):
    state = row['state']
    source = state['source_id']
    # The session is already checked for ownership. Retired tasks stay available
    # for recovery without adding them to the catalogue for new submissions.
    payload = store.saved_task(source) or source_payload(source, pid)
    saved = row['browser_case']
    # If the browser never received the last committed reply, reconstruct from
    # server-authoritative requests instead of restoring an older transcript.
    if not saved or (saved.get('feedback_turns') or [{}])[-1].get('version') != state['version']:
        records = store.query("select input,public_reply,created_at from research.requests where session_id=%s and status='completed' and kind<>'transformation' order by created_at", (state['id'],))
        turns, transcript, conversation = [], [], []
        for record in records:
            inp, reply = store.unpack(record['input']), store.unpack(record['public_reply'])
            at = record['created_at'].isoformat() if record.get('created_at') else ''
            student = inp.get('message', '')
            if not student and inp['trigger'] != 'submission':
                student = 'I have finished my changes. Please review my diagram.'
            if student:
                transcript.append({'role':'user','text':student,'trigger':inp['trigger'],'at':at})
            entry = {'role':'assistant','text':reply.get('text_feedback', reply['content']), 'feedback':reply, 'at':at}
            targets = list(dict.fromkeys(reply.get('acknowledgment_ids', []) + reply.get('focus_ids', [])))
            if not targets and reply.get('mechanism_paths'):
                targets = list(dict.fromkeys(step['relation_id'] for path in reply['mechanism_paths'] for step in path['steps']))
            if targets and reply.get('visual_delivery') in {'automatic','on-request'}:
                entry['visual'] = {'ids':targets,'action':reply['visual_action'],'tone':'next',
                    'scene':inp.get('scene') or state['committed']['scene'],
                    'mechanism':{'paths':reply.get('mechanism_paths', []),'condition':reply.get('mechanism_condition','')}}
            transcript.append(entry)
            turns.append({**reply,'trigger':inp['trigger'],'student':student,
                          'submitted_snapshot':{'scene':inp.get('scene'), 'explanation':inp.get('explanation',''), 'edits':inp.get('edits',[])}})
            conversation.extend([{'role':'user','content':student or inp['trigger']},{'role':'assistant','content':reply['content']}])
        saved = dict(source=payload['record'], original_model=state['original']['scene'], original_image=payload['original'],
                     committed_work=state['committed'], current_draft=state['committed'], question=payload.get('question'),
                     feedback_session=state['id'], feedback_turns=turns, interaction_log=transcript, conversation=conversation)
    requirements = state.get('learning_requirements')
    if isinstance(requirements, str):
        requirements = requirements.splitlines()
    return {'payload':payload,'case':saved,'state':{
        'session_id':state['id'], 'drawing_version':state['drawing_version'], 'edit_enabled':state['edit_enabled'],
        'awaiting_revision_reason':state['awaiting_revision_reason'], 'initial_explanation':state['original']['explanation'],
        'learning_requirements':requirements or [], 'sub_kcs':state.get('sub_kcs')}}


def reconstruct(pid, sid, rid, data):
    work = store.directory / 'requests' / rid
    work.mkdir(parents=True, exist_ok=True)
    try:
        raw, size, suffix = core.decode_upload(data)
        question_image = core.decode_question_image(data)
        task = core.feedback.text(data.get('task',''), 4000)
        client = RecordingClient(core.client(), store, sid, rid)
        response, scene = core.TransformationAgent(client, core.TRANSFORMATION_MODEL, core.PROFILE).transform(
            data['image'], task, question_image, size)
        original = 'data:image/' + ('jpeg' if suffix == '.jpg' else suffix[1:]) + ';base64,' + base64.b64encode(raw).decode()
        payload = {'scene':scene, 'record':{'id':sid, 'width':size[0], 'height':size[1], 'task':task,
                    'sha256':hashlib.sha256(raw).hexdigest()}, 'original':original,
                   'question':{'id':sid + '_task','text':task,'image':question_image},
                   'provenance':{'model':response.model,'response_id':response.id,'provider':core.API_PROVIDER,
                                 'usage':response.usage.model_dump() if response.usage else None}}
        result = {'status':'completed','payload':payload}
        journal(work / 'transformation.json', result)
        store.artifact(rid, 'transformation.json', result)
        store.query("update research.requests set status='completed',public_reply=%s,finished_at=now() where id=%s",
                    (core_json(store.pack(result)), rid))
    except Exception as exc:
        journal(work / 'transformation_error.json', safe_error(exc))
        store.fail_request(rid, safe_error(exc))


def core_json(value):
    from psycopg.types.json import Jsonb
    return Jsonb(value)


@app.post('/api/reconstruct')
async def upload(request: Request, background: BackgroundTasks):
    data = await body(request)
    # Validate before accepting a job; never queue arbitrary image URLs.
    core.decode_upload(data)
    core.decode_question_image(data)
    core.feedback.text(data.get('task', ''), 4000)
    sid, rid = 'upload_' + uuid.uuid4().hex, str(uuid.uuid4())
    await run_in_threadpool(store.create_session, sid, request.state.pid, sid)
    await run_in_threadpool(store.start_request, rid, sid, 'transformation', data)
    background.add_task(reconstruct, request.state.pid, sid, rid, data)
    return JSONResponse({'id':sid}, status_code=202)


@app.get('/api/jobs/{sid}')
def job(sid: str, request: Request):
    owned(sid, request.state.pid)
    row = store.query("select status,public_reply from research.requests where session_id=%s and kind='transformation'", (sid,), one=True)
    if not row:
        raise ValueError('Drawing job not found.')
    if row['status'] == 'completed':
        return store.unpack(row['public_reply'])
    if row['status'] == 'running':
        return {'status':'running'}
    return {'status':'failed','error':'The drawing request could not complete. Its record has been preserved.'}


@app.get('/api/resume-case')
def resume(request: Request, session_id: str | None = None):
    pid = request.state.pid
    if session_id is None:
        latest = store.latest(pid)
        if not latest:
            return Response(status_code=204)
        session_id = latest['id']
    row = store.session(session_id, pid)
    if not row or not row['state']:
        return Response(status_code=404)
    return recovery_bundle(row, pid)


@app.get('/workspace')
@app.get('/index.html')
def workspace(request: Request):
    pid = request.state.pid
    markup = (RUNTIME / 'app/index.html').read_text()
    markup = markup.replace('data-participant=""', f'data-participant="{pid}"')
    if store.latest(pid):
        markup = markup.replace('id="continueLastSession" hidden', 'id="continueLastSession"')
    return HTMLResponse(markup)


@app.get('/{path:path}')
def static(path: str):
    if path == 'cloud.js':
        return FileResponse(HERE / 'cloud.js', media_type='text/javascript')
    if path not in STATIC:
        return JSONResponse({'error':'Not found.'}, status_code=404)
    return FileResponse(RUNTIME / 'app' / path)
