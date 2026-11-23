"""Build a portable teaching-runtime snapshot; never copy .env or research runs."""
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / 'experiments/open_ended_sketch'
TARGET = HERE / 'runtime/experiments/open_ended_sketch'
EXAMPLES = ('drawedumath-1507569', 'drawedumath-1228910', 'sketchjudge-ph029-ans-02', 'sketchjudge-ph007')


def build():
    if not SOURCE.is_dir():
        raise SystemExit('Run this builder in the research workspace. The generated runtime is committed to the deployment repository.')
    with TemporaryDirectory(dir=TARGET.parent) as directory:
        staged = Path(directory) / TARGET.name
        manifest = build_runtime(staged)
        shutil.rmtree(TARGET)
        staged.rename(TARGET)
    (HERE / 'runtime_manifest.json').write_text(json.dumps(manifest, indent=2))
    print(f'Prepared standalone runtime with {len(EXAMPLES)} examples.')


def build_runtime(staged):
    hashes = {}
    for folder, patterns in [('', ('*.py',)), ('app', ('*.py', '*.js', '*.css', '*.html', 'catalog.json')),
                             ('app/avatars', ('*.svg',)), ('prompts', ('*.md',))]:
        for pattern in patterns:
            for src in sorted((SOURCE / folder).glob(pattern)):
                relative = src.relative_to(SOURCE)
                dst = staged / relative
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                hashes[str(relative)] = hashlib.sha256(src.read_bytes()).hexdigest()
    # A server-allocated ID lets failed initial Agent calls remain associated
    # with a durable session. This field is never accepted from HTTP clients.
    path = staged / 'app/feedback.py'
    text = path.read_text()
    old = "id='feedback_'+uuid.uuid4().hex,runtime_version=RUNTIME_VERSION"
    assert text.count(old) == 1, 'Review changed feedback source before rebuilding.'
    path.write_text(text.replace(old, "id=data.get('_server_session_id') or 'feedback_'+uuid.uuid4().hex,runtime_version=RUNTIME_VERSION"))
    # Keep one readable snapshot function for autosave and the existing export.
    path = staged / 'app/app.js'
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
    path = staged / 'app/index.html'
    text = path.read_text().replace('<script src="/app.js"', '<script src="/cloud.js" defer></script><script src="/app.js"')
    text = text.replace('<span class="workspace-tag">Learning workspace</span>',
                        '<form class="workspace-tag" id="signOut" data-participant="" action="/logout" method="post">'
                        '<button type="submit">Sign out</button></form>')
    path.write_text(text)
    # The checked-in catalogue pins the approved drawings, rubric, and display titles.
    catalogue = json.loads((TARGET / 'app/examples.json').read_text())
    entries = {entry['id']: entry for entry in catalogue}
    for example_id in EXAMPLES:
        relative = Path('examples') / example_id
        if entries[example_id]['run'] != relative.as_posix():
            raise ValueError(f'Unexpected example directory for {example_id}.')
        shutil.copytree(TARGET / relative, staged / relative)
    portable = [entries[example_id] for example_id in EXAMPLES]
    (staged / 'app/examples.json').write_text(json.dumps(portable, ensure_ascii=False, indent=2))
    return {
        'source': 'experiments/open_ended_sketch', 'source_sha256': hashes,
        'deployed_sha256': {str(p.relative_to(staged)):hashlib.sha256(p.read_bytes()).hexdigest()
                            for p in sorted(staged.rglob('*')) if p.is_file()},
        'examples': list(EXAMPLES), 'patches': ['server-owned session id', 'browser autosave hook', 'workspace sign-out form'],
        'teaching_prompts_modified': False, 'historical_outputs_modified': False,
    }


if __name__ == '__main__':
    build()
