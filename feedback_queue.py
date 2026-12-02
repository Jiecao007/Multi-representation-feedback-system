"""Persist accepted feedback on the worker's disk and bound model concurrency."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import logging
from threading import Lock

from recording import journal


class FeedbackQueueFull(Exception):
    pass


class FeedbackInProgress(Exception):
    pass


class FeedbackJob:
    def __init__(self, path, pid, session_key):
        self.path = path
        self.pid = pid
        self.session_key = session_key
        self.status = {'event': 'queued'}
        self.lock = Lock()
        self.subscribers = set()

    def publish(self, event):
        with self.lock:
            if event['event'] != 'preview':
                self.status = event
            for loop, inbox in self.subscribers:
                try:
                    loop.call_soon_threadsafe(inbox.put_nowait, event)
                except RuntimeError:
                    pass  # The disconnected subscriber's event loop has closed.

    async def events(self):
        inbox = asyncio.Queue()
        subscriber = (asyncio.get_running_loop(), inbox)
        with self.lock:
            inbox.put_nowait(self.status)
            self.subscribers.add(subscriber)
        try:
            while True:
                try:
                    event = await asyncio.wait_for(inbox.get(), timeout=10)
                except TimeoutError:
                    event = {'event': 'heartbeat'}
                yield event
                if event['event'] in {'complete', 'error'}:
                    return
        finally:
            with self.lock:
                self.subscribers.discard(subscriber)


class FeedbackQueue:
    def __init__(self, directory, process, *, workers, capacity):
        self.directory = directory / 'feedback_queue'
        self.directory.mkdir(exist_ok=True)
        self.process = process
        self.capacity = capacity
        self.lock = Lock()
        self.jobs = {}
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='feedback')
        # The database journal is recovered before constructing this queue.
        # The processor checks prior requests before making any model calls.
        pending = sorted(self.directory.glob('*.json'), key=lambda path: path.stat().st_mtime_ns)
        with self.lock:
            for path in pending:
                saved = json.loads(path.read_text())
                self._schedule(path, saved['pid'], saved['data'])

    def close(self):
        self.executor.shutdown(wait=True, cancel_futures=True)

    @staticmethod
    def session_key(pid, data):
        sid = data.get('session_id')
        if data.get('trigger') != 'submission' and isinstance(sid, str) and sid:
            return pid, sid
        return None

    def submit(self, pid, rid, data):
        with self.lock:
            job = self.jobs.get(rid)
            if job is not None:
                if job.pid != pid:
                    raise ValueError('This feedback request is unavailable.')
                return job
            session_key = self.session_key(pid, data)
            if session_key and any(job.session_key == session_key for job in self.jobs.values()):
                raise FeedbackInProgress('Feedback for this session is already queued or being prepared. Please wait.')
            if len(self.jobs) >= self.capacity:
                raise FeedbackQueueFull('Feedback is at capacity. Your request has not started. Please wait and try again.')
            path = self.directory / f'{rid}.json'
            journal(path, {'pid': pid, 'data': data})
            return self._schedule(path, pid, data)

    def _schedule(self, path, pid, data):
        job = FeedbackJob(path, pid, self.session_key(pid, data))
        self.jobs[path.stem] = job
        self.executor.submit(self._run, job)
        return job

    def _run(self, job):
        terminal = {'event': 'error', 'error': 'Feedback could not finish. Reload to restore saved work before retrying.'}

        def emit(event):
            nonlocal terminal
            if event['event'] in {'complete', 'error'}:
                terminal = event
            else:
                job.publish(event)

        job.publish({'event': 'processing'})
        try:
            saved = json.loads(job.path.read_text())
            self.process(job.pid, job.path.stem, saved['data'], emit)
        except Exception:
            logging.getLogger('uvicorn.error').error('Feedback queue worker failed for request %s', job.path.stem)
        finally:
            with self.lock:
                try:
                    job.path.unlink()
                except OSError:
                    logging.getLogger('uvicorn.error').error('Could not remove feedback queue file for request %s', job.path.stem)
                self.jobs.pop(job.path.stem)
            job.publish(terminal)
