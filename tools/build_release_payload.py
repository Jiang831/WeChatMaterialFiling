"""Assemble a WMF release payload for external publisher approval and signing."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))
from verify_r4e4 import SOURCE_MANIFEST, safe_name, sha256_file, verify_source

INDEX = 'release.json'
SIGNATURE = 'release.sig'
PRODUCT = 'WMF.Product.exe'
HASH = re.compile('[a-f0-9]{64}')


def audit(command, *inputs):
    with tempfile.TemporaryDirectory(prefix='wmf-release-audit-') as scratch:
        base = Path(scratch)
        nuget = Path(os.environ.get('NUGET_PACKAGES') or Path.home() / '.nuget/packages')
        build = subprocess.run(['dotnet', 'build', PROJECT / 'tools/ReleaseAudit/ReleaseAudit.csproj',
                                '-c', 'Release', '--source', nuget, '-p:NuGetAudit=false',
                                '--artifacts-path', base / 'obj', '-o', base / 'audit'],
                               capture_output=True, timeout=120)
        if build.returncode:
            raise ValueError('RELEASE_AUDIT_BUILD_FAILED')
        args = ['dotnet', base / 'audit/ReleaseAudit.dll', command, *inputs]
        if command in ('archive', 'exercise'):
            stage = base / 'stage'
            stage.mkdir()
            args.append(stage)
        result = subprocess.run(args, capture_output=True, timeout=180)
        expected = b'ISOLATED_DRILL_PASS' if command == 'exercise' else b'VERIFIED'
        if result.returncode or result.stdout.strip() != expected:
            reason = result.stderr.strip()
            raise ValueError(reason.decode('ascii') if re.fullmatch(rb'[a-zA-Z0-9_]{1,100}', reason)
                             else 'RELEASE_AUDIT_FAILED')


def check_signed_copy(original, signed, expected):
    # WMF's unsigned x64 apphost can gain a checksum, a certificate table and alignment padding only.
    raw = bytearray(original.read_bytes())
    if hashlib.sha256(raw).hexdigest() != expected or raw[:2] != b'MZ':
        raise ValueError('Unverified source apphost')
    if not len(raw) < signed.stat().st_size <= len(raw) + 4 * 1024 * 1024:
        raise ValueError('Invalid signed apphost size')
    blob = signed.read_bytes()
    pe = struct.unpack_from('<I', raw, 60)[0]
    header = pe + 24
    if raw[pe:pe+4] != b'PE\0\0' or raw[header:header+2] != b'\x0b\x02':
        raise ValueError('Expected a PE32+ apphost')
    checksum = header + 64
    security = header + 112 + 4 * 8
    offset, size = struct.unpack_from('<II', blob, security)
    if (raw[security:security+8] != bytes(8) or offset != (len(raw)+7) // 8 * 8
            or size < 8 or offset + size != len(blob)):
        raise ValueError('Unexpected apphost certificate layout')
    raw[checksum:checksum+4] = blob[checksum:checksum+4]
    raw[security:security+8] = blob[security:security+8]
    if raw.ljust(offset, b'\0') != blob[:offset]:
        raise ValueError('Signed apphost differs from verified build')


def reject_links(path):
    if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
        raise ValueError('Linked release assembly path')


def regular_members(root):
    reject_links(root)
    if not root.is_dir():
        raise ValueError('Release assembly directory not found')
    for member in sorted(root.rglob('*')):
        reject_links(member)
        if member.is_file():
            name = member.relative_to(root).as_posix()
            if not safe_name(name) or len(name) > 240:
                raise ValueError(f'Invalid release member: {name}')
            yield name, member


def prepare(directory, product, pillow, verification, *, signed_product=None, signed_sha256=None):
    if (signed_product is None) != (signed_sha256 is None):
        raise ValueError('Supply both signed product and approved SHA-256')
    if signed_product is not None:
        reject_links(signed_product)
        if signed_product.name != PRODUCT or not HASH.fullmatch(signed_sha256):
            raise ValueError('Invalid signed product or approved SHA-256')
    reject_links(verification)
    reject_links(directory)
    if directory.exists():
        raise ValueError('Use a new release assembly directory')
    source = verify_source(PROJECT)
    result = json.loads(verification.read_bytes())
    if not all((product / name).is_file() for name in ('WMF.Product.exe', 'WMF.Product.dll', 'coreclr.dll')):
        raise ValueError('Use a complete Win-x64 self-contained publish directory')
    if not (pillow / 'PIL/__init__.py').is_file():
        raise ValueError('Use the locked private Pillow installation')
    if (result['source'].get('sha256') != source['sha256'] or result['regression'].get('status') != 'PASS'
            or result.get('dependencies', {}).get('status') != 'PASS'
            or result['windows_publish'].get('status') != 'PASS'
            or result['windows_publish']['artifact_sha256'].get('WMF.Product.dll') != sha256_file(product / 'WMF.Product.dll')):
        raise ValueError('Product payload does not match its verified source and Windows publish')

    def add(files, name, path):
        if name.casefold() in files:
            raise ValueError(f'Conflicting release member: {name}')
        files[name.casefold()] = (name, path)

    files = {}
    expected = {SOURCE_MANIFEST: source['sha256']}
    for item in json.loads((PROJECT / SOURCE_MANIFEST).read_bytes())['files']:
        name = item['path']
        if ((name.startswith('src/') and name.endswith('.py'))
                or (name.startswith('config/') and Path(name).suffix in {'.json', '.sql', '.txt'})):
            add(files, name, PROJECT / name)
            expected[name] = item['sha256']
    add(files, SOURCE_MANIFEST, PROJECT / SOURCE_MANIFEST)
    for name, path in regular_members(product):
        if path.suffix.lower() != '.pdb':
            add(files, f'app/{name}', path)
    for name, path in regular_members(pillow):
        private_pillow = name.startswith('PIL/') or (name.startswith('pillow-') and '.dist-info/' in name)
        if private_pillow and '__pycache__' not in path.parts and path.suffix != '.pyc':
            add(files, f'.r4-product/python-deps/{name}', path)

    for prefix in ('app', '.r4-product/python-deps'):
        for name, digest in result.get('runtime_files', {}).get(prefix, {}).items():
            expected[f'{prefix}/{name}'] = digest
    if set(expected) != {name for name, _ in files.values()}:
        raise ValueError('Release files differ from the verified inventory')
    original_digest = expected['app/' + PRODUCT]
    if (result['windows_publish']['artifact_sha256'].get(PRODUCT) != original_digest
            or sha256_file(product / PRODUCT) != original_digest):
        raise ValueError('Published apphost changed after verification')
    if signed_product is not None:
        name = 'app/' + PRODUCT
        files[name.casefold()] = (name, signed_product)
        expected[name] = signed_sha256
    with tempfile.TemporaryDirectory(prefix='wmf-prepare-', dir=directory.parent) as work:
        stage = Path(work) / 'payload'
        summary = write_payload(stage, files, expected)
        if signed_product is not None:
            staged = stage / 'app' / PRODUCT
            check_signed_copy(product / PRODUCT, staged, original_digest)
            audit('product', staged, signed_sha256)
        stage.rename(directory)
    return summary | {'original_exe_sha256': original_digest, 'signed_exe_sha256': signed_sha256}


def write_payload(directory, files, expected):
    directory.mkdir()
    hashes = {}
    for name, path in sorted(files.values()):
        reject_links(path)
        output = directory / name
        output.parent.mkdir(parents=True, exist_ok=True)
        with path.open('rb') as source, output.open('xb') as target:
            shutil.copyfileobj(source, target)
        hashes[name] = sha256_file(output)
        if hashes[name] != expected[name]:
            raise ValueError(f'Release file changed after validation: {name}')
    index = directory / INDEX
    with index.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump({'schema': 'wmf.release.v1', 'platform': 'win-x64', 'data_contract': 'wmf.r4d.data.v1',
                   'files': hashes}, stream, sort_keys=True, indent=2)
        stream.write('\n')
    return {'status': 'AWAITING_PUBLISHER_SIGNATURE', 'manifest_sha256': sha256_file(index), 'files': len(hashes)}


def pack(directory, signature, output, *, public_key, publisher_key_sha256):
    index = directory / INDEX
    for path in (index, signature, output, public_key):
        reject_links(path)
    if not HASH.fullmatch(publisher_key_sha256) or public_key.stat().st_size > 8192 or sha256_file(public_key) != publisher_key_sha256:
        raise ValueError('PUBLISHER_PIN_MISMATCH')
    if output.resolve().is_relative_to(directory.resolve()) or index.stat().st_size > 524288:
        raise ValueError('Invalid ZIP destination or manifest size')
    if output.exists() or output.suffix != '.zip' or not 256 <= signature.stat().st_size <= 1024:
        raise ValueError('Expected a detached RSA signature and a new ZIP destination')
    metadata = {INDEX: index.read_bytes(), SIGNATURE: signature.read_bytes()}
    files = json.loads(metadata[INDEX])['files']
    if not isinstance(files, dict) or not files or set(files).intersection(metadata):
        raise ValueError('Invalid release inventory')
    expected_names = {INDEX, *files}
    if expected_names != {name for name, _ in regular_members(directory)}:
        raise ValueError('Prepared release members changed')
    with tempfile.TemporaryDirectory(prefix='wmf-release-build-', dir=output.parent) as scratch:
        pending = Path(scratch) / output.name
        with zipfile.ZipFile(pending, 'x', compression=zipfile.ZIP_DEFLATED) as bundle:
            for name in sorted(expected_names | {SIGNATURE}):
                info = zipfile.ZipInfo(name)
                info.compress_type = zipfile.ZIP_DEFLATED
                if name in metadata:
                    bundle.writestr(info, metadata[name])
                    continue
                with (directory / name).open('rb') as source, bundle.open(info, 'w') as target:
                    shutil.copyfileobj(source, target)
        with zipfile.ZipFile(pending) as bundle:
            for member, digest in files.items():
                with bundle.open(member) as source:
                    if hashlib.file_digest(source, 'sha256').hexdigest() != digest:
                        raise ValueError(f'Prepared release digest changed: {member}')
        audit('archive', pending, public_key, publisher_key_sha256)
        if os.name == 'nt':
            pending.rename(output)
        else:
            os.link(pending, output)
    return {'status': 'ASSEMBLED_VERIFY_WITH_TRUSTED_LAUNCHER', 'zip_sha256': sha256_file(output),
            'native_preflight': 'PASS', 'publisher_key_sha256': publisher_key_sha256}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='command', required=True)
    actions.add_parser('exercise')
    generate = actions.add_parser('prepare')
    generate.add_argument('directory', type=Path)
    generate.add_argument('--product', type=Path, required=True)
    generate.add_argument('--pillow', type=Path, required=True)
    generate.add_argument('--verification', type=Path, required=True)
    generate.add_argument('--signed-product', type=Path)
    generate.add_argument('--signed-sha256')
    assemble = actions.add_parser('pack')
    assemble.add_argument('directory', type=Path)
    assemble.add_argument('--signature', type=Path, required=True)
    assemble.add_argument('--public-key', type=Path, required=True)
    assemble.add_argument('--publisher-key-sha256', required=True)
    assemble.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'exercise':
            audit('exercise')
            result = dict(status='ISOLATED_DRILL_PASS', test_key_only=True, installed=False, release_decision='RELEASE_BLOCKED')
        elif args.command == 'prepare':
            result = prepare(args.directory.absolute(), args.product.absolute(), args.pillow.absolute(), args.verification.absolute(),
                             signed_product=args.signed_product.absolute() if args.signed_product else None,
                             signed_sha256=args.signed_sha256)
        else:
            result = pack(args.directory.absolute(), args.signature.absolute(), args.output.absolute(),
                          public_key=args.public_key.absolute(), publisher_key_sha256=args.publisher_key_sha256)
        print(json.dumps(result))
    except (OSError, ValueError, KeyError, TypeError, struct.error, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
        parser.exit(2, f'{error}\n')
