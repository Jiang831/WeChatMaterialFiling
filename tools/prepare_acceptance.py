"""Create a fresh local acceptance root, empty databases and a verified baseline."""

import contextlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))
import foundation
from product_service import Store, handle


def check_local_folder(folder):
    for part in (folder, *folder.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError('LINKED_ACCEPTANCE_PATH')


def backup_database(source, destination):
    with contextlib.closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db:
        with contextlib.closing(sqlite3.connect(destination)) as backup:
            db.backup(backup)
            if backup.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise ValueError('BASELINE_DATABASE_INVALID')


def prepare(workspace):
    parent = workspace.absolute() / '.r4-product' / 'acceptance'
    check_local_folder(parent)
    parent.mkdir(parents=True, exist_ok=True)
    session = Path(tempfile.mkdtemp(prefix='wmf-', dir=parent))
    root = foundation.initialize(session / 'runtime-root')
    store = Store(root, private=session / 'task-control')
    destination = session / 'local-materials'
    destination.mkdir()
    reports = session / 'reports'
    reports.mkdir()
    baseline = session / 'baseline'
    baseline.mkdir()
    files = [(root / '.wmf-project.json', 'wmf-project.json'),
             (root / 'data/settings.json', 'settings.json'), (root / 'data/groups.json', 'groups.json')]
    for source, name in files:
        shutil.copyfile(source, baseline / name)
    for source in (root / 'data/state.db', store.db):
        backup_database(source, baseline / source.name)

    # Exercise a copy restore with no attempt to overwrite a running database.
    restored = session / 'restore-check'
    restored.mkdir()
    for name in ('state.db', 'control.db'):
        backup_database(baseline / name, restored / name)
    checks = {
        'schema': 'wmf.acceptance-preparation.v1',
        'state_database': foundation.status(root)['db_check'],
        'restored_databases': 'PASS',
        'rules': handle(store, {'command': 'legacy', 'request': {'command': 'list'}}),
        'tasks': handle(store, {'command': 'tasks'}),
        'baseline_sha256': {path.name: foundation.sha(path) for path in sorted(baseline.iterdir())},
        'wechat': 'NOT_RUN', 'unc_nas': 'NOT_RUN',
    }
    foundation.atomic_json(reports / 'preparation.json', checks)
    (session / '.wmf-acceptance').write_bytes(b'wmf.acceptance.v1\n')
    return {'session': str(session), 'runtime_root': str(root), 'local_destination': str(destination),
            'report': str(reports / 'preparation.json'), 'checks': checks}


if __name__ == '__main__':
    if len(sys.argv) != 1:
        sys.exit('Usage: python -I -B -X utf8 tools/prepare_acceptance.py')
    print(json.dumps(prepare(PROJECT), ensure_ascii=True, indent=2))
