"""Build a portable teaching-runtime snapshot; never copy .env or research runs."""
import hashlib
import json
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / 'experiments/open_ended_sketch'
TARGET = HERE / 'runtime/experiments/open_ended_sketch'
EXAMPLES = ('math-number-line', 'sketchjudge-ph007', 'sketchjudge-ph029-ans-02')


def build():
    if not SOURCE.is_dir():
        raise SystemExit('Run this builder in the research workspace. The generated runtime is committed to the deployment repository.')
    sys.path.insert(0, str(SOURCE / 'app'))
    from annotated_dataset import rubric_for_question

    if TARGET.exists():
        shutil.rmtree(TARGET)
    hashes = {}
    for folder, patterns in [('', ('*.py',)), ('app', ('*.py', '*.js', '*.css', '*.html', 'catalog.json')),
                             ('app/avatars', ('*.svg',)), ('prompts', ('*.md',))]:
        for pattern in patterns:
            for src in sorted((SOURCE / folder).glob(pattern)):
                relative = src.relative_to(SOURCE)
                dst = TARGET / relative
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                hashes[str(relative)] = hashlib.sha256(src.read_bytes()).hexdigest()
    # A server-allocated ID lets failed initial Agent calls remain associated
    # with a durable session. This field is never accepted from HTTP clients.
    path = TARGET / 'app/feedback.py'
    text = path.read_text()
    old = "id='feedback_'+uuid.uuid4().hex,runtime_version=RUNTIME_VERSION"
    assert text.count(old) == 1, 'Review changed feedback source before rebuilding.'
    path.write_text(text.replace(old, "id=data.get('_server_session_id') or 'feedback_'+uuid.uuid4().hex,runtime_version=RUNTIME_VERSION"))
    # Keep one readable snapshot function for autosave and the existing export.
    path = TARGET / 'app/app.js'
    text = path.read_text()
    start = text.index("$('save').onclick=()=>{const data=")
    end = text.index(';', start)
    fragment = text[start:end]
    marker = ',url=URL.createObjectURL'
    split = fragment.index(marker)
    expression = fragment[len("$('save').onclick=()=>{const data="):split]
    text = text[:start] + 'function cloudCaseSnapshot(){return ' + expression + ';}\n' + text[start:]
    text = text.replace('startWorkspace();', 'window.CloudPersistence?.start();\nstartWorkspace();')
    path.write_text(text)
    path = TARGET / 'app/index.html'
    text = path.read_text().replace('<script src="/app.js"', '<script src="/cloud.js" defer></script><script src="/app.js"')
    text = text.replace('<span class="workspace-tag">Learning workspace</span>',
                        '<form class="workspace-tag" id="signOut" data-participant="" action="/logout" method="post">'
                        '<button type="submit">Sign out</button></form>')
    path.write_text(text)
    entries = {entry['id']: entry for entry in json.loads((SOURCE / 'app/examples.json').read_text())}
    portable = []
    for example in EXAMPLES:
        entry = entries[example]
        origin = SOURCE / entry['run']
        sid = entry['sample']
        directory = TARGET / 'examples' / example
        directory.mkdir(parents=True)
        manifest = json.loads((origin / f'{sid}.input_manifest.json').read_text())
        for key, name in [('original_path', 'student'), ('question_image_path', 'question')]:
            if not manifest.get(key):
                continue
            src = Path(manifest[key])
            if not src.is_absolute():
                src = origin / src
            filename = name + src.suffix.lower()
            shutil.copyfile(src, directory / filename)
            manifest[key] = filename
        (directory / f'{sid}.input_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
        shutil.copyfile(origin / f'{sid}.scene.json', directory / f'{sid}.scene.json')
        report = [r for r in json.loads((origin / 'report.json').read_text()) if r['id'] == sid]
        for record in report:
            source_image = record.get('source_image')
            if isinstance(source_image, str) and Path(source_image).is_absolute():
                record['source_image'] = Path(source_image).name
        (directory / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
        bundled = {**entry, 'run': 'examples/' + example}
        if manifest.get('question_id'):
            rubric = rubric_for_question(manifest['question_id'], manifest['task'])
            if rubric:
                bundled['sub_kcs'] = rubric
        portable.append(bundled)
    (TARGET / 'app/examples.json').write_text(json.dumps(portable, ensure_ascii=False, indent=2))
    (HERE / 'runtime_manifest.json').write_text(json.dumps({
        'source': 'experiments/open_ended_sketch', 'source_sha256': hashes,
        'deployed_sha256': {str(p.relative_to(TARGET)):hashlib.sha256(p.read_bytes()).hexdigest()
                            for p in sorted(TARGET.rglob('*')) if p.is_file()},
        'examples': list(EXAMPLES), 'patches': ['server-owned session id', 'browser autosave hook', 'workspace sign-out form'],
        'teaching_prompts_modified': False, 'historical_outputs_modified': False,
    }, indent=2))
    print('Prepared standalone runtime with three examples.')


if __name__ == '__main__':
    build()
