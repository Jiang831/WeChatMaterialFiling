"""Verify and retain versioned WMF candidates in an isolated local package store."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import zipfile

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))
from verify_r4e4 import PACKAGE_INDEX, safe_name, verify_candidate

SHA256 = re.compile(r'[0-9a-f]{64}\Z')
MARKER = 'wmf.candidate-store.v1\n'


def check_path(path):
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise ValueError('LINKED_PACKAGE_STORE_PATH')
    if path.is_file() and path.stat().st_nlink != 1:
        raise ValueError('LINKED_PACKAGE_STORE_FILE')


def open_store(store):
    check_path(store)
    store.mkdir(parents=True, exist_ok=True)
    marker = store / '.wmf-candidate-store'
    check_path(marker)
    if not marker.exists():
        if any(store.iterdir()):
            raise ValueError('NONEMPTY_UNOWNED_PACKAGE_STORE')
        with marker.open('x', encoding='ascii', newline='\n') as stream:
            stream.write(MARKER)
    if marker.read_text(encoding='ascii') != MARKER:
        raise ValueError('UNKNOWN_PACKAGE_STORE')
    database = store / 'selection.db'
    for path in (database, store / 'selection.db-journal', store / 'selection.db-wal', store / 'selection.db-shm'):
        check_path(path)
    return sqlite3.connect(database, timeout=2)


def release_path(store, digest):
    if not SHA256.fullmatch(digest):
        raise ValueError('EXPECTED_FULL_SHA256')
    path = store / 'releases' / f'{digest}.zip'
    check_path(path)
    return path


def stage(store, source, digest):
    path = release_path(store, digest)
    if path.exists():
        return verify_candidate(path, expected_digest=digest)
    if not source.is_file():
        raise ValueError('PACKAGE_MISSING')
    path.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='stage-', dir=store) as scratch:
        copy = Path(scratch) / 'package.zip'
        shutil.copyfile(source, copy)
        verified = verify_candidate(copy, expected_digest=digest)
        copy.rename(path)
    return verified | {'filename': path.name}


def prepare(store, digest):
    package = release_path(store, digest)
    destination = store / 'prepared' / digest
    check_path(destination)
    destination.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='prepare-', dir=store) as scratch:
        work = Path(scratch)
        snapshot = work / 'package.zip'
        shutil.copyfile(package, snapshot)
        verified = verify_candidate(snapshot, expected_digest=digest)
        with zipfile.ZipFile(snapshot) as archive:
            manifest = archive.read(PACKAGE_INDEX)
            expected = json.loads(manifest)['files'] | {PACKAGE_INDEX: hashlib.sha256(manifest).hexdigest()}
            if not destination.exists():
                target = work / 'bundle'
                target.mkdir()
                for name in expected:
                    if not safe_name(name):
                        raise ValueError('INVALID_PAYLOAD_MEMBER')
                    output = target / name
                    output.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(name) as source, output.open('xb') as stream:
                        shutil.copyfileobj(source, stream)
            else:
                target = destination
            actual = set()
            for file in target.rglob('*'):
                check_path(file)
                if file.is_dir():
                    continue
                name = file.relative_to(target).as_posix()
                with file.open('rb') as stream:
                    if hashlib.file_digest(stream, 'sha256').hexdigest() != expected.get(name):
                        raise ValueError(f'Prepared member digest mismatch: {name}')
                actual.add(name)
            if actual != expected.keys():
                raise ValueError('Prepared member missing')
            if target != destination:
                target.rename(destination)
    return verified | {'filename': package.name, 'prepared_directory': str(destination)}


def manage(store, command, digest=None, source=None):
    with closing(open_store(store)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS selection (id INTEGER PRIMARY KEY CHECK (id=1), current TEXT, previous TEXT)')
        db.execute('INSERT OR IGNORE INTO selection VALUES (1, NULL, NULL)')
        current, previous = db.execute('SELECT current, previous FROM selection WHERE id=1').fetchone()
        result = {'status': 'CHECKED', 'current': current, 'previous': previous, 'release_decision': 'RELEASE_BLOCKED'}
        if command == 'stage':
            return result | {'status': 'STAGED', 'package': stage(store, source, digest)}
        if command == 'prepare':
            return result | {'status': 'PREPARED', 'package': prepare(store, digest)}
        if command in ('select', 'rollback'):
            target = previous if command == 'rollback' else digest
            if not target:
                raise ValueError('NO_PREVIOUS_PACKAGE')
            # Recheck the actual prepared tree even on a repeated selection.
            # A valid cache ZIP does not establish the state of its extracted files.
            verified = prepare(store, target)
            if target != current:
                db.execute('UPDATE selection SET current=?, previous=? WHERE id=1', (target, current))
                current, previous = target, current
            return result | {'status': 'SELECTED', 'current': current, 'previous': previous, 'package': verified}
        return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--store', type=Path, required=True)
    commands = cli.add_subparsers(dest='command', required=True)
    commands.add_parser('status')
    commands.add_parser('rollback')
    commands.add_parser('select').add_argument('--sha256', required=True)
    commands.add_parser('prepare').add_argument('--sha256', required=True)
    out = commands.add_parser('stage')
    out.add_argument('--sha256', required=True)
    out.add_argument('zip', type=Path)
    args = cli.parse_args()
    store = args.store.absolute()
    # Candidate staging is confined to the development cache.
    parent = PROJECT / '.r4-product'
    if not store.is_relative_to(parent) or store == parent or '..' in store.parts:
        cli.error('--store must be a dedicated directory under .r4-product')
    try:
        result = manage(store, args.command, getattr(args, 'sha256', None), getattr(args, 'zip', None))
    except (KeyError, OSError, TypeError, ValueError, sqlite3.Error, zipfile.BadZipFile) as error:
        print(json.dumps({'status': 'BLOCKED', 'reason': str(error)}, ensure_ascii=True))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
