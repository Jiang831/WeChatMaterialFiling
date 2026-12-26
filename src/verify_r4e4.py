"""Internal Windows source, regression, and publish verification."""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


PROJECT = Path(__file__).resolve().parents[1]
STAGE = 'R4-E4-D'
BASELINE = 'config/regression-e4a-tests.txt'
SOURCE_MANIFEST = 'DEV4.source-manifest.json'
ACTION = 'quicker/WMF_2.0_S4_R4D_DEV4.v2.json'
WRAPPERS = (SOURCE_MANIFEST, 'StartProductR4.ps1', 'OpenProductS4.cmd', ACTION, 'README-E4D.md')
ARTIFACTS = ('WMF.Product.exe', 'WMF.Product.dll')
PACKAGE_INDEX = 'candidate-manifest.json'


def safe_name(name):
    return (re.fullmatch(r'[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*', name)
            and all(part not in ('.', '..') and not part.endswith('.') and not Path(part).is_reserved()
                    for part in name.split('/')))


def sha256_file(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def release_inventory(root, *, pillow=False):
    """Bind every shipped runtime file to its verified build, excluding transient caches."""
    files = {}
    if root.is_symlink() or root.is_junction():
        raise ValueError('Linked runtime root')
    for path in sorted(root.rglob('*')):
        if path.is_symlink() or path.is_junction():
            raise ValueError('Linked runtime member')
        if not path.is_file():
            continue
        name = path.relative_to(root).as_posix()
        if pillow:
            if not (name.startswith('PIL/') or (name.startswith('pillow-') and '.dist-info/' in name)):
                continue
            if '__pycache__' in path.parts or path.suffix == '.pyc':
                continue
        elif path.suffix.lower() == '.pdb':
            continue
        if not safe_name(name):
            raise ValueError('Unsafe runtime member')
        files[name] = sha256_file(path)
    return files


def verify_source(project):
    manifest = project / SOURCE_MANIFEST
    raw = manifest.read_bytes()
    records = json.loads(raw)
    if records['version'] != 'S4-R4-D-DEV4' or not records['files']:
        raise ValueError('Unexpected source manifest version or empty manifest')
    paths = set()
    for item in records['files']:
        name = item['path']
        key = name.lower()
        if not safe_name(name) or key in paths:
            raise ValueError(f'Invalid or repeated manifest path: {name}')
        file = (project / name).resolve()
        if not file.is_relative_to(project.resolve()):
            raise ValueError(f'Source path points outside the project: {name}')
        if hashlib.sha256(file.read_bytes()).hexdigest() != item['sha256']:
            raise ValueError(f'Source hash mismatch: {name}')
        paths.add(key)
    if BASELINE not in paths:
        raise ValueError('Source manifest does not cover the test baseline')
    return {'status': 'PASS', 'files': len(paths), 'sha256': hashlib.sha256(raw).hexdigest()}


def check_action_export(action):
    """Validate project routing and known incompatible inputs without launching Quicker."""
    if action['Id']!='a5cde030-ad78-41e0-8ca8-78a2cbc2a04f':
        raise ValueError('Unexpected Quicker action identity')
    menus=[line.rsplit('|',1)[-1] for line in action['Options']['ContextMenuData'].splitlines() if line.strip()]
    if menus!=['environment','update','open','groups']:
        raise ValueError('Unexpected Quicker menu routes')
    steps=action['OperationPayload']['Steps']
    live=[step for step in steps if not step.get('Disabled')]
    routes=[i for i,step in enumerate(live) if step['StepRunnerKey']=='sys:assign' and
            step['InputParams']['input'].get('VarKey')=='quicker_in_param' and step['OutputParams']['output']=='wm_entry']
    if len(routes)!=1:raise ValueError('Missing Quicker entry assignment')
    launches=[s['InputParams']['script']['Value'] for s in live[routes[0]+1:] if s['StepRunnerKey']=='sys:csscript']
    if len(launches)!=1 or not all(x in launches[0] for x in (
            'GetVarValue("wm_entry")','if(command=="")command="collect";',
            'Array.IndexOf(new[]{"collect","environment","update","open","groups"},command)<0',
            'WMF_RESULT:HANDOFF','WMF_RESULT:CANCELLED')):
        raise ValueError('Unexpected Quicker launcher routing')
    notices=[child['InputParams'] for step in live for child in step.get('IfSteps',[])
             if child['StepRunnerKey']=='sys:notify' and not child.get('Disabled')]
    if (Counter(p['type']['Value'] for p in notices)!=Counter(Info=2,Error=2)
            or any('style' in p or not p['msg']['Value'].strip() for p in notices)):
        raise ValueError('Invalid Quicker notification inputs')
    return {'status':'STATIC_PASS','entries':1+len(menus),'notifications':len(notices),'executed':False}


def candidate_files(project, publish_dir, source_hash, artifact_hashes):
    manifest = json.loads((project / SOURCE_MANIFEST).read_bytes())
    members = {entry['path']: project / entry['path'] for entry in manifest['files']}
    members.update({name: project / name for name in WRAPPERS})
    for name in ('OpenProductS4.cmd', ACTION):
        text = members[name].read_text(encoding='utf-8-sig').lower()
        if source_hash not in text or sha256_file(members['StartProductR4.ps1']) not in text:
            raise ValueError(f'Bootstrap digest references do not match: {name}')
    # Match the Windows bootstrap cache key. All ProductUI top-level inputs must be reviewed.
    ui = 'src/ProductUI/'
    names = sorted((name for name in members if name.startswith(ui) and '/' not in name[len(ui):]), key=str.casefold)
    if {item.name for item in (project / ui).iterdir() if item.is_file()} != {Path(name).name for name in names}:
        raise ValueError('Published UI inputs do not match the source manifest')
    stamp = ''.join(sha256_file(members[name]).upper() for name in names)
    cache = '.r4-product/' + hashlib.sha256(stamp.encode()).hexdigest()
    payload = {}
    for path in sorted(publish_dir.rglob('*')):
        if path.is_symlink() or path.is_junction():
            raise ValueError('A linked publish payload is not supported')
        if path.is_file() and path.suffix.lower() != '.pdb':
            name = path.relative_to(publish_dir).as_posix()
            payload[name] = sha256_file(path)
            members[cache + '/' + name] = path
    if set(artifact_hashes) != set(ARTIFACTS) or any(payload.get(name) != value for name, value in artifact_hashes.items()):
        raise ValueError('Publish artifacts do not match the verification report')
    return members, cache, payload


def verify_candidate(path, *, expected_digest=None):
    digest = sha256_file(path)
    if expected_digest is None:
        sidecar = path.with_name(path.name + '.sha256')
        expected_digest, filename = sidecar.read_text(encoding='ascii').strip().split('  ', 1)
        if filename != path.name:
            raise ValueError('Candidate checksum filename mismatch')
    if expected_digest != digest:
        raise ValueError('Candidate ZIP digest mismatch')
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len({name.lower() for name in names}) != len(names) or not all(safe_name(name) for name in names):
            raise ValueError('Unsafe or repeated candidate ZIP member')
        meta = json.loads(archive.read(PACKAGE_INDEX))
        if (meta['stage'] != STAGE or meta['release_decision'] != 'RELEASE_BLOCKED'
                or set(names) != {PACKAGE_INDEX, *meta['files']}
                or not set(WRAPPERS) <= set(meta['files'])):
            raise ValueError('Unexpected candidate manifest or file list')
        for name, expected in meta['files'].items():
            with archive.open(name) as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                    raise ValueError(f'Candidate member digest mismatch: {name}')
        if meta['source_sha256'] != meta['files'][SOURCE_MANIFEST]:
            raise ValueError('Candidate source manifest digest mismatch')
        source = json.loads(archive.read(SOURCE_MANIFEST))
        if any(meta['files'].get(entry['path']) != entry['sha256'] for entry in source['files']):
            raise ValueError('Candidate sources do not match their manifest')
        cache = meta['publish_cache']
        prefix = cache + '/'
        index_name = prefix + 'files.json'
        payload = json.loads(archive.read(index_name))
        checked = {prefix + item['path']: item['sha256'] for item in payload}
        if (len(checked) != len(payload) or not all(prefix + name in checked for name in ARTIFACTS)
                or {name for name in names if name.startswith(prefix)} != {index_name, *checked}
                or any(meta['files'].get(name) != expected for name, expected in checked.items())):
            raise ValueError('Candidate publish-cache index mismatch')
    return {'status': 'PASS', 'filename': path.name, 'sha256': digest, 'files': len(names), 'build': meta['build']}


def assemble_candidate(project, evidence, verification):
    source = verify_source(project)['sha256']
    if source != verification['source']['sha256']:
        raise ValueError('Sources changed after verification')
    members, cache, payload = candidate_files(project, evidence / 'publish', source,
                                              verification['windows_publish']['artifact_sha256'])
    if verification.get('runtime_files', {}).get('app') != payload:
        raise ValueError('Publish inventory changed after verification')
    index_name = cache + '/files.json'
    generated = {index_name: json.dumps([{'path': name, 'sha256': digest} for name, digest in payload.items()],
                                       sort_keys=True).encode('utf-8')}
    files = {name: sha256_file(path) for name, path in members.items()}
    files[index_name] = hashlib.sha256(generated[index_name]).hexdigest()
    names = {*members, *generated, PACKAGE_INDEX}
    if len(names) != len({name.lower() for name in names}) or not all(safe_name(name) for name in names):
        raise ValueError('Unsafe or colliding candidate paths')
    build = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:12]
    generated[PACKAGE_INDEX] = json.dumps({'stage': STAGE, 'build': build, 'source_sha256': source,
        'publish_cache': cache, 'release_decision': 'RELEASE_BLOCKED', 'files': files}, sort_keys=True, indent=2).encode('utf-8')
    path = evidence / f'WMF2_{STAGE}_{build}_candidate.zip'
    temporary = path.with_suffix('.zip.partial')
    with zipfile.ZipFile(temporary, 'x') as archive:
        for name in sorted(names):
            info = zipfile.ZipInfo(name)  # Stable timestamps, entry order and permissions.
            info.compress_type = zipfile.ZIP_DEFLATED
            if name in generated:
                archive.writestr(info, generated[name])
            else:
                with members[name].open('rb') as stream, archive.open(info, 'w') as target:
                    shutil.copyfileobj(stream, target)
    digest = sha256_file(temporary)
    result = verify_candidate(temporary, expected_digest=digest)
    temporary.rename(path)
    with path.with_name(path.name + '.sha256').open('x', encoding='ascii', newline='\n') as stream:
        stream.write(f'{digest}  {path.name}\n')
    return result | {'filename': path.name}


def test_ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_ids(item)
        else:
            yield item.id()


def regress(project, stream):
    expected = (project / BASELINE).read_text(encoding='utf-8').splitlines()
    if not expected or '' in expected or len(set(expected)) != len(expected):
        raise ValueError('Invalid E4-A test baseline')
    loader = unittest.TestLoader()
    suite = loader.discover(str(project / 'tests'))
    discovered = Counter(test_ids(suite))
    missing = sorted(set(expected) - discovered.keys())
    duplicates = sorted(name for name, count in discovered.items() if count > 1)
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    counts = {name: len(getattr(result, field)) for name, field in (
        ('failures', 'failures'), ('errors', 'errors'), ('skipped', 'skipped'),
        ('expected_failures', 'expectedFailures'), ('unexpected_successes', 'unexpectedSuccesses'),
    )}
    passed = (result.wasSuccessful() and not any(counts.values()) and not loader.errors
              and not missing and not duplicates and result.testsRun == sum(discovered.values()))
    return {'status': 'PASS' if passed else 'FAIL', 'ran': result.testsRun,
            'baseline': len(expected), 'missing': missing, 'duplicates': duplicates,
            'discovery_errors': loader.errors, **counts}


def publish(project, evidence, env):
    dotnet = shutil.which('dotnet.exe')
    cache = Path(env.get('NUGET_PACKAGES') or Path.home() / '.nuget' / 'packages')
    if not dotnet or not cache.is_dir():
        return {'status': 'BLOCKED', 'reason': '.NET SDK or local NuGet cache unavailable'}
    output = evidence / 'publish'
    command = [dotnet, 'publish', 'src/ProductUI/WMF.Product.csproj', '-c', 'Release',
               '-r', 'win-x64', '--self-contained', 'true', '--source', str(cache),
               '-p:ContinuousIntegrationBuild=true', '-p:DebugType=None', '-p:PathMap='+str(project)+'=/_/WMF2',
               '--artifacts-path', str(evidence / 'msbuild'), '-o', str(output)]
    with (evidence / 'windows-publish.log').open('wb') as stream:
        result = subprocess.run(command, cwd=project, env=env, stdout=stream, stderr=subprocess.STDOUT)
    artifacts = {name: sha256_file(output / name) for name in ARTIFACTS if (output / name).is_file()}
    return {'status': 'PASS' if result.returncode == 0 and len(artifacts) == len(ARTIFACTS) else 'FAIL',
            'exit_code': result.returncode, 'artifact_sha256': artifacts}


def verify(project, evidence):
    result = {'stage': STAGE, 'platform': platform.platform(), 'python': platform.python_version(),
              'architecture_bits': 8 * struct.calcsize('P'), 'utc': datetime.now(timezone.utc).isoformat(),
              'source': {'status': 'NOT_RUN'}, 'dependencies': {'status': 'NOT_RUN'},
              'regression': {'status': 'NOT_RUN'}, 'windows_publish': {'status': 'NOT_RUN'},
              'quicker_gui': 'NOT_RUN', 'wechat': 'NOT_RUN', 'production_gate': 'BLOCKED'}
    if sys.platform != 'win32' or sys.version_info[:2] != (3, 12) or struct.calcsize('P') != 8:
        result['preflight'] = {'status': 'BLOCKED', 'reason': 'Windows with Python 3.12 x64 required'}
        return result
    try:
        result['source'] = verify_source(project)
        result['quicker_export'] = check_action_export(json.loads((project/ACTION).read_text(encoding='utf-8-sig')))
    except (OSError, KeyError, TypeError, ValueError) as error:
        result['source'] = {'status': 'FAIL', 'reason': str(error)}
        return result

    private = project / '.r4-product' / 'python-deps'
    original_temp = tempfile.tempdir
    # Keep filesystem fixtures on the user's default Windows temporary volume.
    # A checkout or evidence directory can live on a drive that disallows junctions.
    with tempfile.TemporaryDirectory(prefix='wmf-verify-fixtures-') as fixtures:
        prefix = [str(private), str(project / 'src')]
        overrides = {'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8', 'PYTHONDONTWRITEBYTECODE': '1',
                     'PYTHONPATH': os.pathsep.join(prefix), 'TEMP': fixtures, 'TMP': fixtures}
        previous = {key: os.environ.get(key) for key in overrides}
        os.environ.update(overrides)
        sys.path[:0] = prefix
        tempfile.tempdir = fixtures
        try:
            with (evidence / 'dependencies.log').open('wb') as stream:
                dependency_results = {}
                for check in ('check', 'video'):
                    child = subprocess.run([sys.executable, '-B', '-X', 'utf8',
                                            'src/product_dependencies.py', check], cwd=project,
                                           stdout=stream, stderr=subprocess.STDOUT)
                    dependency_results[check] = child.returncode
            result['dependencies'] = {'status': 'BLOCKED' if any(dependency_results.values()) else 'PASS',
                                      **dependency_results}
            with (evidence / 'python-regression.log').open('w', encoding='utf-8') as stream:
                result['regression'] = regress(project, stream)
        finally:
            sys.path[:] = [entry for entry in sys.path if entry not in prefix]
            tempfile.tempdir = original_temp
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    # SDK background services can keep log handles open after dotnet publish exits.
    # Finish the isolated Python fixtures first and give the SDK its own temp area.
    sdk_temp = evidence / 'sdk-temp'
    sdk_temp.mkdir()
    sdk_env = dict(os.environ, TEMP=str(sdk_temp), TMP=str(sdk_temp),
                   DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE='true')
    result['windows_publish'] = publish(project, evidence, sdk_env)
    if result['windows_publish']['status'] == 'PASS' and result['dependencies']['status'] == 'PASS':
        result['runtime_files'] = {
            'app': release_inventory(evidence / 'publish'),
            '.r4-product/python-deps': release_inventory(private, pillow=True),
        }
    return result


def main():
    parser = argparse.ArgumentParser(description='WMF E4-D internal validation and candidate assembly')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--candidate', action='store_true')
    mode.add_argument('--verify-candidate', type=Path)
    args = parser.parse_args()
    if args.verify_candidate:
        try:
            print(json.dumps(verify_candidate(args.verify_candidate), ensure_ascii=False, indent=2))
        except (OSError, KeyError, RuntimeError, TypeError, ValueError, zipfile.BadZipFile) as error:
            print(f'Candidate verification failed: {error}', file=sys.stderr)
            return 1
        return 0
    parent = PROJECT / '.r4-product' / 'verify-e4d'
    parent.mkdir(parents=True, exist_ok=True)
    evidence = Path(tempfile.mkdtemp(prefix=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-'), dir=parent))
    try:
        result = verify(PROJECT, evidence)
    except Exception as error:
        (evidence / 'verification-error.txt').write_text(str(error), encoding='utf-8')
        raise
    checks = [result[name]['status'] for name in ('source', 'dependencies', 'regression', 'windows_publish')]
    result['candidate'] = {'status': 'NOT_RUN'}
    if args.candidate:
        if all(check == 'PASS' for check in checks):
            try:
                result['candidate'] = assemble_candidate(PROJECT, evidence, result)
            except (OSError, KeyError, RuntimeError, TypeError, ValueError, zipfile.BadZipFile) as error:
                result['candidate'] = {'status': 'FAIL', 'reason': str(error)}
        else:
            result['candidate'] = {'status': 'BLOCKED', 'reason': 'Windows validation did not pass'}
        checks.append(result['candidate']['status'])
    path = evidence / 'summary.json'
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'{STAGE} Windows verification: {path}')
    if 'FAIL' in checks:
        return 1
    return 0 if all(check == 'PASS' for check in checks) else 2


if __name__ == '__main__':
    sys.exit(main())
