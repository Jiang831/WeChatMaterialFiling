"""Audit a captured WMF wheelhouse offline without installing or importing it."""

import argparse
import ast
import email
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import foundation
import runtime_manager


def license_metadata(path):
    with zipfile.ZipFile(path) as archive:
        member = next(
            name for name in archive.namelist()
            if name.count('/') == 1 and name.endswith('.dist-info/METADATA')
        )
        metadata = email.message_from_bytes(archive.read(member))
        prefix = member.removesuffix('METADATA')
        license_files = []
        for name in archive.namelist():
            if not name.startswith(prefix) or name.endswith('/'):
                continue
            relative = name.removeprefix(prefix)
            if relative.startswith('licenses/') or relative.lower().startswith(('license', 'copying', 'notice')):
                license_files.append(relative)
        return {
            'expression': metadata.get('License-Expression'),
            'classifiers': [value for value in metadata.get_all('Classifier', [])
                            if value.startswith('License ::')],
            'bundled_license_files': len(license_files),
        }


def audit_entry(lock):
    if lock['upstream'] == foundation.LOCK['candidate']['version']:
        return foundation.LOCK['candidate']
    entry = runtime_manager.review_catalog().get(runtime_manager.digest(lock))
    if not entry or entry['version'] != lock['upstream']:
        raise ValueError('UNREVIEWED_DEPENDENCIES')
    return entry


def static_checks(wheel, entry):
    if entry == foundation.LOCK['candidate']:
        return runtime_manager.static_signatures(wheel)
    if foundation.sha(wheel) != entry['sha256']:
        raise ValueError('WHEEL_HASH_MISMATCH')
    checks = {}
    with zipfile.ZipFile(wheel) as archive:
        for mod, cls in [('db', 'WeChatDB'), ('media', 'MediaDownloader')]:
            data = archive.read('wechatauto/' + mod + '.py')
            if hashlib.sha256(data).hexdigest() != entry[mod + '_sha256']:
                raise ValueError('MODULE_HASH_MISMATCH')
            node = next(x for x in ast.parse(data).body if isinstance(x, ast.ClassDef) and x.name == cls)
            for fn in node.body:
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                name = cls + '.' + fn.name
                if name in runtime_manager.REQ:
                    args = fn.args
                    keys = {a.arg for a in args.args + args.posonlyargs + args.kwonlyargs}
                    checks[name] = set(runtime_manager.REQ[name]) <= keys
    return {'checks': checks, 'complete': checks.keys() == runtime_manager.REQ.keys() and all(checks.values())}


def audit(lock_path, wheelhouse):
    runtime_manager.require_windows()
    lock_bytes = lock_path.read_bytes()
    lock = json.loads(lock_bytes)
    if wheelhouse.is_symlink() or wheelhouse.is_junction() or not wheelhouse.is_dir():
        raise ValueError('INVALID_WHEELHOUSE_DIRECTORY')
    with tempfile.TemporaryDirectory(prefix='wmf-upstream-audit-') as scratch:
        stage = Path(scratch)
        wheels = stage / 'wheels'
        wheels.mkdir()
        for path in wheelhouse.iterdir():
            if not runtime_manager.WHEEL.fullmatch(path.name) or path.is_symlink() or not path.is_file():
                raise ValueError('UNEXPECTED_WHEELHOUSE_ENTRY')
            shutil.copyfile(path, wheels / path.name)

        entry = audit_entry(lock)
        lock_id = runtime_manager.validate_lock(lock, wheels, entry)
        requirements = stage / 'constraints.txt'
        requirements.write_text(''.join(
            f"{item['name']}=={item['version']}\n" for item in lock['wheels']
        ), encoding='ascii')
        plan_path = stage / 'plan.json'
        command = [
            sys.executable, '-I', '-B', '-m', 'pip', '--isolated', '--disable-pip-version-check',
            '--no-input', '--no-cache-dir', 'install', '--dry-run', '--ignore-installed',
            '--no-index', '--find-links', str(wheels), '--only-binary=:all:',
            '--constraint', str(requirements), '--report', str(plan_path),
            f"wechatauto-replica=={lock['upstream']}",
        ]
        result = subprocess.run(command, cwd=stage, env=runtime_manager.safe_env(),
                                capture_output=True, timeout=180, check=False)
        if result.returncode:
            raise ValueError(f'OFFLINE_DEPENDENCY_RESOLUTION_FAILED_{result.returncode}')
        plan = json.loads(plan_path.read_bytes())
        resolved = [(runtime_manager.canon(item['metadata']['name']), item['metadata']['version'])
                    for item in plan['install']]
        expected = [(item['name'], item['version']) for item in lock['wheels']]
        if sorted(resolved) != sorted(expected):
            raise ValueError('LOCK_DOES_NOT_MATCH_RESOLVED_CLOSURE')

        upstream = lock['upstream']
        top = next(item for item in lock['wheels'] if item['name'] == 'wechatauto-replica')
        signatures = static_checks(wheels / top['filename'], entry)
        if not signatures['complete']:
            raise ValueError('UPSTREAM_STATIC_INTERFACE_INCOMPLETE')
        runtime_manager.validate_lock(lock, wheels, entry)
        return {
            'status': 'OFFLINE_CLOSURE_VERIFIED',
            'upstream': upstream,
            'platform': lock['target'],
            'captured_lock_file_sha256': hashlib.sha256(lock_bytes).hexdigest(),
            'lock_id': lock_id,
            'wheel_count': len(lock['wheels']),
            'pip_version': plan['pip_version'],
            'static_interface_checks': signatures['checks'],
            'license_inventory': [
                item | license_metadata(wheels / item['filename']) for item in lock['wheels']
            ],
            'origin_and_license_review': 'PENDING',
            'runtime_semantics': 'NOT_RUN',
            'activation_allowed': False,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lock', required=True, type=Path)
    parser.add_argument('--wheelhouse', required=True, type=Path)
    args = parser.parse_args()
    try:
        report = audit(args.lock, args.wheelhouse)
    except (foundation.Blocked, KeyError, OSError, TypeError, ValueError,
            subprocess.TimeoutExpired, zipfile.BadZipFile, StopIteration) as error:
        reason = str(error) if isinstance(error, (foundation.Blocked, ValueError)) else type(error).__name__
        print(json.dumps({'status': 'BLOCKED', 'reason': reason, 'activation_allowed': False}))
        return 2
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
