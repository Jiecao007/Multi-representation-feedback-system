"""Backend-only Postgres records and content-addressed private image storage."""
import base64
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import re
from threading import BoundedSemaphore
from urllib.parse import quote

import httpx
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


ARTIFACT_UPSERT = '''insert into research.artifacts(request_id,name,data) values(%s,%s,%s)
                     on conflict(request_id,name) do update set data=excluded.data'''


class BusyError(ValueError):
    pass


class Store:
    def __init__(self, *, connection_limit=12):
        self.dsn = os.environ['DATABASE_URL']
        self.url = os.environ['SUPABASE_URL'].rstrip('/')
        self.key = os.environ['SUPABASE_SERVICE_ROLE_KEY']
        self.bucket = os.getenv('SUPABASE_STORAGE_BUCKET', 'research-files')
        self.directory = Path(os.getenv('DATA_DIR', './local_data')).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.manifest = json.loads((Path(__file__).parent / 'runtime_manifest.json').read_text())
        self.manifest['deployment_commit'] = os.getenv('RENDER_GIT_COMMIT', 'local')
        self.http = httpx.Client(timeout=60, headers={'apikey': self.key, 'Authorization': 'Bearer ' + self.key})
        self._active_connection = ContextVar('active_store_connection', default=None)
        self._connection_slots = BoundedSemaphore(connection_limit)

    def close(self):
        self.http.close()

    @contextmanager
    def connection(self):
        active = self._active_connection.get()
        if active is not None:
            yield active
            return
        with self._connection_slots, psycopg.connect(
            self.dsn, connect_timeout=10, autocommit=True, row_factory=dict_row
        ) as connection:
            yield connection

    @contextmanager
    def reuse_connection(self):
        with self.connection() as connection:
            token = self._active_connection.set(connection)
            try:
                yield connection
            finally:
                self._active_connection.reset(token)

    def query(self, sql, args=(), *, one=False):
        with self.connection() as connection:
            result = connection.execute(sql, args)
            if result.description:
                return result.fetchone() if one else result.fetchall()

    @contextmanager
    def lock(self, sid):
        # One Render instance, session-pooler/direct connection (not transaction
        # pooler): a DB advisory lock also protects against overlapping requests.
        with self.reuse_connection() as connection:
            acquired = connection.execute(
                'select pg_try_advisory_lock(hashtextextended(%s,0)) as acquired', (sid,)).fetchone()['acquired']
            if not acquired:
                raise BusyError('This session is already processing a request. Please wait.')
            try:
                yield
            finally:
                if not connection.closed:
                    connection.execute('select pg_advisory_unlock(hashtextextended(%s,0))', (sid,))

    def pack(self, value):
        """Losslessly replace image data URLs with private-file references."""
        return self._pack(value, {})

    def _pack(self, value, images):
        if isinstance(value, dict):
            return {k: self._pack(v, images) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._pack(v, images) for v in value]
        if isinstance(value, str) and value.startswith('data:image/'):
            if value in images:
                return images[value]
            if not re.fullmatch(r'data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=\r\n]+', value):
                return value
            header, body = value.split(',', 1)
            raw = base64.b64decode(body.replace('\r','').replace('\n',''), validate=True)
            mime = header[5:-7]
            digest = hashlib.sha256(raw).hexdigest()
            path = 'images/' + digest
            known = self.query('select path from research.files where path=%s', (path,), one=True)
            if not known:
                response = self.http.post(self.url + '/storage/v1/object/' + quote(self.bucket) + '/' + path,
                                          content=raw, headers={'Content-Type': mime, 'x-upsert': 'true'})
                response.raise_for_status()
                self.query('insert into research.files(path,mime_type,bytes,sha256) values(%s,%s,%s,%s) on conflict do nothing',
                           (path, mime, len(raw), digest))
            images[value] = {'$image': {'path': path, 'header': header}}
            return images[value]
        return value

    def unpack(self, value):
        return self._unpack(value, {})

    def _unpack(self, value, images):
        if isinstance(value, dict):
            if set(value) == {'$image'}:
                image = value['$image']
                path = image['path']
                if path not in images:
                    response = self.http.get(self.url + '/storage/v1/object/authenticated/' + quote(self.bucket) + '/' + path)
                    response.raise_for_status()
                    images[path] = base64.b64encode(response.content).decode()
                return image['header'] + ',' + images[path]
            return {k: self._unpack(v, images) for k, v in value.items()}
        if isinstance(value, list):
            return [self._unpack(v, images) for v in value]
        return value

    def participant(self, pid, name):
        row = self.query('''insert into research.participants(id,display_name) values(%s,%s)
                           on conflict(id) do update set display_name=excluded.display_name
                           where research.participants.display_name is null
                           returning id''', (pid, name), one=True)
        return str(row['id']) if row else None

    def participant_name(self, pid):
        row = self.query('select display_name from research.participants where id=%s', (pid,), one=True)
        return row['display_name'] if row else None

    def task(self, entry, payload, manifest):
        self.query('''insert into research.tasks(id,title,payload,runtime_manifest) values(%s,%s,%s,%s)
                      on conflict(id) do update set title=excluded.title,payload=excluded.payload,
                      runtime_manifest=excluded.runtime_manifest,updated_at=now()''',
                   (entry['id'], entry['title'], Jsonb(self.pack(payload)), Jsonb(manifest)))

    def saved_task(self, source_id):
        row = self.query('select payload from research.tasks where id=%s', (source_id,), one=True)
        return self.unpack(row['payload']) if row else None

    def create_session(self, sid, pid, source):
        self.query('insert into research.sessions(id,participant_id,source_id,runtime_manifest) values(%s,%s,%s,%s)',
                   (sid, pid, source, Jsonb(self.manifest)))

    def session(self, sid, pid):
        result = self.query('select * from research.sessions where id=%s and participant_id=%s', (sid, pid), one=True)
        return self.unpack(result) if result else None

    def owns_session(self, sid, pid):
        return self.query('select 1 from research.sessions where id=%s and participant_id=%s', (sid, pid), one=True) is not None

    def browser_version(self, sid, pid):
        row = self.query("select (state->>'version')::integer as version from research.sessions where id=%s and participant_id=%s",
                         (sid, pid), one=True)
        return row['version'] if row else None

    def feedback_session(self, sid, pid):
        result = self.query('select state,pending_evaluation from research.sessions where id=%s and participant_id=%s',
                            (sid, pid), one=True)
        # Tutor reads the task figure. Evaluation receives the initial or newly
        # submitted image from the request. Keep previous response images as
        # private references so the session can be saved without downloading them.
        if result and result['state'] and 'question_image' in result['state']:
            result['state']['question_image'] = self.unpack(result['state']['question_image'])
        return result

    def latest(self, pid):
        return self.query('select id from research.sessions where participant_id=%s and state is not null order by updated_at desc limit 1',
                          (pid,), one=True)

    def start_request(self, rid, sid, kind, data):
        packed = self.pack(data)
        with self.connection() as connection, connection.transaction():
            connection.execute('insert into research.requests(id,session_id,kind,input) values(%s,%s,%s,%s)',
                               (rid, sid, kind, Jsonb(packed)))
            # Student text is retained even when a later Agent fails.
            connection.execute('''insert into research.messages(session_id,request_id,role,content,metadata)
                                  values(%s,%s,'student',%s,%s) on conflict do nothing''',
                               (sid, rid, data.get('message') or ('I have finished my changes. Please review my diagram.'
                                if kind in {'revision','workspace-complete'} else ''),
                                Jsonb({'trigger': kind, 'explanation': data.get('explanation', '')})))

    def finish_request(self, rid, sid, data, reply, state):
        packed_state, packed_reply = self.pack([state, reply])
        with self.connection() as c, c.transaction():
            c.execute('''update research.sessions set state=%s,pending_evaluation=null,updated_at=now()
                         where id=%s and (state is null or (state->>'version')::integer<%s)''',
                      (Jsonb(packed_state), sid, state['version']))
            c.execute("update research.requests set status='completed',public_reply=%s,finished_at=now() where id=%s", (Jsonb(packed_reply), rid))
            c.execute("insert into research.messages(session_id,request_id,role,content,metadata) values(%s,%s,'tutor',%s,%s) on conflict do nothing",
                      (sid, rid, reply.get('text_feedback', reply.get('content', '')), Jsonb(packed_reply)))
            if data['trigger'] in {'submission', 'revision', 'workspace-complete'}:
                evaluation = None
                if reply['evaluation_updated']:
                    evaluation = packed_reply.get('evaluation', packed_state.get('last_evaluation'))
                image = packed_state.get('evaluation_image')
                screenshot = image.get('$image', {}).get('path') if isinstance(image, dict) else None
                c.execute('''insert into research.submissions(session_id,request_id,kind,drawing_version,submission_version,snapshot,evaluation,screenshot_asset_path)
                             values(%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing''',
                          (sid, rid, data['trigger'], state.get('drawing_version'), state.get('submission_version'),
                           Jsonb(packed_state['committed']), Jsonb(evaluation) if evaluation is not None else None, screenshot))

    def save_state(self, sid, state):
        self.query('update research.sessions set state=%s,updated_at=now() where id=%s', (Jsonb(self.pack(state)), sid))

    def save_pending(self, sid, pending):
        self.query('update research.sessions set pending_evaluation=%s where id=%s',
                   (Jsonb(self.pack(pending)) if pending is not None else None, sid))

    def fail_request(self, rid, error):
        self.query("update research.requests set status='failed',error=%s,finished_at=now() where id=%s and status<>'completed'", (Jsonb(error), rid))

    def save_browser(self, sid, sequence, case):
        self.query('''update research.sessions set browser_case=%s,browser_sequence=%s,updated_at=now()
                      where id=%s and browser_sequence<%s''', (Jsonb(self.pack(case)), sequence, sid, sequence))

    def event(self, sid, key, kind, data):
        self.query('insert into research.events(session_id,event_key,kind,data) values(%s,%s,%s,%s) on conflict do nothing',
                   (sid, key, kind, Jsonb(self.pack(data))))

    def artifact(self, rid, name, data):
        self.query(ARTIFACT_UPSERT, (rid, name, Jsonb(self.pack(data))))

    def call(self, record):
        self.query('''insert into research.agent_calls
          (id,session_id,request_id,role,provider,model,status,input,response,parsed_output,usage,error,elapsed_seconds,finished_at)
          values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,case when %s='started' then null else now() end)
          on conflict(id) do update set status=excluded.status,response=excluded.response,
          parsed_output=excluded.parsed_output,usage=excluded.usage,error=excluded.error,
          elapsed_seconds=excluded.elapsed_seconds,finished_at=excluded.finished_at''',
                   tuple(record[k] for k in ('id','session_id','request_id','role','provider','model','status')) +
                   tuple(Jsonb(self.pack(record.get(k))) for k in ('input','response','parsed_output','usage','error')) +
                   (record.get('elapsed_seconds'), record['status']))

    def archive(self, rid, directory):
        directory = Path(directory)
        records = []
        for path in sorted(directory.rglob('*')):
            if path.is_file() and path.suffix in {'.json', '.md'} and path.name != 'commit.json':
                text = path.read_text()
                records.append((str(path.relative_to(directory)), json.loads(text) if path.suffix == '.json' else text))
        if not records:
            return
        rows = [(rid, name, Jsonb(data)) for name, data in self.pack(records)]
        with self.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(ARTIFACT_UPSERT, rows)

    def interrupt_old_requests(self):
        self.query("update research.requests set status='interrupted',finished_at=now() where status='running'")
        self.query("update research.agent_calls set status='interrupted',finished_at=now() where status='started'")
