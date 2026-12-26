"""Build or verify an internal, source-only development archive."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))
from verify_r4e4 import SOURCE_MANIFEST, WRAPPERS, safe_name, sha256_file, verify_source

INDEX = 'development-manifest.json'
SCHEMA = 'wmf.development-archive.v1'
SUPPLEMENT = 'tools/development-files.txt'


def check_paths(names):
    if len({name.lower() for name in names}) != len(names) or not all(safe_name(name) for name in names):
        raise ValueError('Unsafe or repeated development archive member')


def source_members(project):
    source = verify_source(project)
    names = {item['path'] for item in json.loads((project / SOURCE_MANIFEST).read_bytes())['files']}
    extra = (project / SUPPLEMENT).read_text(encoding='utf-8').splitlines()
    check_paths(extra)
    names.update(WRAPPERS)
    names.update(extra)
    check_paths([*names, INDEX])
    root = project.resolve()
    members = {}
    for name in sorted(names):
        path = root / name
        # Reject a referenced file or parent supplied through directory redirection.
        rel_parts = Path(name).parts
        for depth in range(1, len(rel_parts) + 1):
            part = root.joinpath(*rel_parts[:depth])
            if part.is_symlink() or part.is_junction():
                raise ValueError(f'Linked source path: {name}')
        if not path.is_file():
            raise ValueError(f'Missing source path: {name}')
        members[name] = path
    return source, members


def verify_archive(path, expected=None):
    digest = sha256_file(path)
    if expected is None:
        sidecar = path.with_name(path.name + '.sha256')
        expected, filename = sidecar.read_text(encoding='ascii').strip().split('  ', 1)
        if filename != path.name:
            raise ValueError('Development archive checksum filename mismatch')
    if expected != digest:
        raise ValueError('Development archive ZIP digest mismatch')
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        check_paths(names)
        meta = json.loads(archive.read(INDEX))
        files = meta['files']
        if (meta['schema'] != SCHEMA or meta['release_decision'] != 'RELEASE_BLOCKED'
                or set(names) != {INDEX, *files} or not {*WRAPPERS, SUPPLEMENT} <= files.keys()):
            raise ValueError('Development archive index mismatch')
        for name, expected_hash in files.items():
            with archive.open(name) as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != expected_hash:
                    raise ValueError(f'Development archive member digest mismatch: {name}')
        source = json.loads(archive.read(SOURCE_MANIFEST))
        extra = archive.read(SUPPLEMENT).decode('utf-8').splitlines()
        check_paths(extra)
        if (meta['source_sha256'] != files[SOURCE_MANIFEST]
                or any(files.get(item['path']) != item['sha256'] for item in source['files'])
                or set(files) != {*WRAPPERS, *extra, *(item['path'] for item in source['files'])}):
            raise ValueError('Development archive does not match its source inventories')
    return {'status': 'PASS', 'sha256': digest, 'files': len(names), 'release_decision': 'RELEASE_BLOCKED'}


def export(project, output):
    if output.suffix.lower() != '.zip':
        raise ValueError('Development archive output must end in .zip')
    source, members = source_members(project)
    files = {name: sha256_file(path) for name, path in members.items()}
    index = json.dumps({
        'schema': SCHEMA,
        'source_sha256': source['sha256'],
        'release_decision': 'RELEASE_BLOCKED',
        'files': files,
    }, indent=2, sort_keys=True).encode('utf-8') + b'\n'
    sidecar = output.with_name(output.name + '.sha256')
    if output.exists() or sidecar.exists():
        raise FileExistsError('Archive output or checksum already exists')
    with tempfile.TemporaryDirectory(prefix='wmf-development-', dir=output.parent) as scratch:
        temp = Path(scratch) / output.name
        with zipfile.ZipFile(temp, 'x') as archive:
            for name in sorted({INDEX, *members}):
                info = zipfile.ZipInfo(name)
                info.compress_type = zipfile.ZIP_DEFLATED
                if name == INDEX:
                    archive.writestr(info, index)
                else:
                    with members[name].open('rb') as stream, archive.open(info, 'w') as target:
                        shutil.copyfileobj(stream, target)
        result = verify_archive(temp, sha256_file(temp))
        checksum = temp.with_name(sidecar.name)
        checksum.write_text(f"{result['sha256']}  {output.name}\n", encoding='ascii', newline='\n')
        # Each complete file is published without replacing any earlier output.
        publish = Path.rename if os.name == 'nt' else os.link
        publish(temp, output)
        try:
            publish(checksum, sidecar)
        except BaseException:
            output.unlink()
            raise
    return verify_archive(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--output', type=Path)
    mode.add_argument('--verify', type=Path)
    args = parser.parse_args()
    try:
        result = verify_archive(args.verify) if args.verify else export(PROJECT, args.output)
    except (KeyError, OSError, TypeError, ValueError, zipfile.BadZipFile) as error:
        parser.exit(1, f'{error}\n')
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
