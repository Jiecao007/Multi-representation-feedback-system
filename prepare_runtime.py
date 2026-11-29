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
    # The hosted workspace opens the task picker. A saved session is opened
    # by the Continue button or by reloading that session's own URL.
    text = text.replace('async function resumeSavedCase(){', "async function resumeSavedCase(sessionId=''){")
    text = text.replace("const response=await fetch('/api/resume-case');",
                        "const query=sessionId?'?'+new URLSearchParams({session_id:sessionId}):'';\n"
                        " const response=await fetch('/api/resume-case'+query);")
    text = text.replace('try{await resumeSavedCase();}', 'try{await window.CloudPersistence.resumeFromLink();}')
    text = text.replace('feedbackSession=response.session_id;',
                        'feedbackSession=response.session_id;window.CloudPersistence.rememberSession(feedbackSession);')
    text = text.replace("$('newSubmission').onclick=()=>{returnToDraft();stop();showScreen('submission');};",
                        "$('newSubmission').onclick=async()=>{await window.CloudPersistence.flush();"
                        "returnToDraft();stop();showScreen('submission');window.CloudPersistence.rememberSession('');};")
    text = text.replace('startWorkspace();', 'window.CloudPersistence?.start();\nstartWorkspace();')
    path.write_text(text)
    path = staged / 'app/index.html'
    text = path.read_text().replace('<script src="/app.js"', '<script src="/cloud.js" defer></script><script src="/app.js"')
    text = text.replace('<span class="workspace-tag">Learning workspace</span>',
                        '<form class="workspace-tag" id="signOut" data-participant="" action="/logout" method="post">'
                        '<button type="submit">Sign out</button></form>')
    text = text.replace('<p>Explain your ideas, then explore them through feedback.</p>',
                        '<p>Choose an example or upload your own drawing.</p>'
                        '<button id="continueLastSession" hidden type="button">Continue last session</button>')
    example = ('<label class="example-label" for="examples">Or try an example<select id="examples">'
               '<option value="">Choose a drawing</option></select></label>')
    assert text.count(example) == 1, 'Review the example selector before rebuilding.'
    text = text.replace(example, '').replace('<h2>Task</h2>', '<h2>Task</h2>' + example.replace('Or try an example', 'Choose an example'))
    path.write_text(text)
    # The checked-in catalogue pins the rubric and display titles. If a curated
    # scene has a workspace bundle, package that bundle for both entry points.
    catalogue = json.loads((TARGET / 'app/examples.json').read_text())
    entries = {entry['id']: entry for entry in catalogue}
    for example_id in EXAMPLES:
        relative = Path('examples') / example_id
        if entries[example_id]['run'] != relative.as_posix():
            raise ValueError(f'Unexpected example directory for {example_id}.')
        source_bundle = SOURCE / relative
        shutil.copytree(source_bundle if source_bundle.is_dir() else TARGET / relative, staged / relative)
    portable = [entries[example_id] for example_id in EXAMPLES]
    (staged / 'app/examples.json').write_text(json.dumps(portable, ensure_ascii=False, indent=2))
    return {
        'source': 'experiments/open_ended_sketch', 'source_sha256': hashes,
        'deployed_sha256': {str(p.relative_to(staged)):hashlib.sha256(p.read_bytes()).hexdigest()
                            for p in sorted(staged.rglob('*')) if p.is_file()},
        'examples': list(EXAMPLES), 'patches': ['server-owned session id', 'browser autosave hook',
                                                'workspace sign-out form', 'explicit saved session recovery'],
        'teaching_prompts_modified': False, 'historical_outputs_modified': False,
    }


if __name__ == '__main__':
    build()
