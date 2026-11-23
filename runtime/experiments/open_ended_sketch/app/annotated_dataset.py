"""Read the final task and checklist workbook for the feedback examples."""
from functools import lru_cache
from pathlib import Path

from openpyxl import load_workbook

WORKBOOK = Path(__file__).resolve().parents[3] / 'Data' / 'final_dataset' / 'Question_KC_150.xlsx'


def _rows(sheet, columns):
    rows = sheet.values
    header = next(rows)
    indices = [header.index(column) for column in columns]
    for row in rows:
        if row[indices[0]] is not None:
            yield tuple(row[index] for index in indices)


@lru_cache(maxsize=1)
def _read(path, modified):
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        tasks = dict(_rows(workbook['Questions'], ('Question ID', 'Main question')))
        rubrics = {}
        for question_id, step, item, kc_id, kc in _rows(workbook['Checklist'], (
            'Question ID', 'Step', 'Checklist', 'Sub-KC ID', 'Transferable sub-KC'
        )):
            groups = rubrics.setdefault(question_id, {})
            group = groups.setdefault(kc_id, {'id': kc_id, 'content': kc, 'checklist': []})
            if group['content'] != kc:
                raise ValueError(f'Conflicting sub-KC content for {question_id}, {kc_id}.')
            group['checklist'].append({'id': str(step), 'content': item})
        return tasks, rubrics
    finally:
        workbook.close()


def rubric_for_question(question_id, task, *, path=WORKBOOK):
    """Match both the stable ID and assessed task before applying a rubric."""
    try:
        modified = path.stat().st_mtime_ns
    except FileNotFoundError:
        return None
    tasks, rubrics = _read(path, modified)
    expected = tasks.get(question_id)
    if not isinstance(task, str) or not isinstance(expected, str) or task.split() != expected.split():
        return None
    groups = rubrics.get(question_id)
    return [{'id': group['id'], 'content': group['content'],
             'checklist': [dict(item) for item in group['checklist']]}
            for group in groups.values()] if groups else None
