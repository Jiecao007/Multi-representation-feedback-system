"""Generate a single transactional script for a new or existing Supabase DB."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def build():
    paths = [HERE / 'schema.sql', *sorted((HERE / 'migrations').glob('*.sql'))]
    chunks = []
    for path in paths:
        # Each source migration may also be run on its own. Strip only its
        # outer transaction, keeping DO blocks and all SQL statements intact.
        lines = [line for line in path.read_text().splitlines()
                 if line.strip().lower() not in {'begin;', 'commit;'}]
        chunks.append('-- Source: ' + str(path.relative_to(HERE)) + '\n' + '\n'.join(lines))
    output = ('-- Supabase initialization.\n'
              '-- Run this entire file in SQL Editor as postgres.\n'
              '-- Creates/extends tables, indexes and views. Does not delete data.\n'
              'begin;\n\n' + '\n\n'.join(chunks) + '\n\ncommit;\n')
    (HERE / 'supabase_setup.sql').write_text(output)
    print('Generated supabase_setup.sql')


if __name__ == '__main__':
    build()
