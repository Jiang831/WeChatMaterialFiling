"""First-run installation. Downloads are pinned, builds run without an index."""
import concurrent.futures
import json
import shutil
import sys
import tempfile
import urllib.parse
import urllib.request
import venv
import zipfile
from pathlib import Path

import foundation as f
import runtime_manager as rm


class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise f.Blocked('UNEXPECTED_REDIRECT')


def download(item, folder):
    url = urllib.parse.urlsplit(item['url'])
    name = url.path.rsplit('/', 1)[-1]
    if (url.scheme != 'https' or url.netloc != 'files.pythonhosted.org'
            or not name.endswith(('.whl', '.tar.gz')) or Path(name).name != name):
        raise f.Blocked('INVALID_PACKAGE_URL')
    path = folder / name
    with urllib.request.build_opener(Direct).open(item['url'], timeout=60) as response, path.open('xb') as out:
        while chunk := response.read(1024 * 1024):
            if out.tell() + len(chunk) > 256 * 1024**2:
                raise f.Blocked('PACKAGE_TOO_LARGE')
            out.write(chunk)
    if f.sha(path) != item['sha256']:
        raise f.Blocked('PACKAGE_HASH_MISMATCH')
    return path


def normalize(source, target, times):
    # ZIP timestamps are the only non-reproducible fields of these six builds.
    with zipfile.ZipFile(source) as z, zipfile.ZipFile(target, 'x') as output:
        for info, stamp in zip(z.infolist(), times, strict=True):
            content = z.read(info)
            info.date_time = tuple(stamp)
            output.writestr(info, content)


def prepare(spec, work, entry):
    wheels = work / 'wheels'
    wheels.mkdir()
    inputs = spec['artifacts']
    with concurrent.futures.ThreadPoolExecutor(5) as pool:
        paths = list(pool.map(lambda item: download(item, work), inputs + spec['build']))
    build = work / 'builder'
    venv.EnvBuilder(with_pip=True).create(build / 'venv')
    if not rm.python_at(build).is_file():
        raise f.Blocked('BUILDER_PYTHON_MISSING')
    pip = [rm.python_at(build), '-I', '-m', 'pip', '--disable-pip-version-check', '--no-input']
    rm.run(pip + ['install', '--no-index', '--no-deps', *paths[len(inputs):]], cwd=work)
    sources = [p for p in paths[:len(inputs)] if p.name.endswith('.tar.gz')]
    rm.run(pip + ['wheel', '--no-index', '--no-cache-dir', '--no-deps', '--no-build-isolation',
                  '-w', work, *sources], timeout=300, cwd=work)
    lock = spec['lock']
    for item, wheel in zip(inputs, lock['wheels'], strict=True):
        name = wheel['filename']
        if Path(name).name != name:
            raise f.Blocked('INVALID_WHEEL_FILENAME')
        if 'times' in item:
            normalize(work / name, wheels / name, item['times'])
        else:
            (work / name).rename(wheels / name)
    rm.validate_lock(lock, wheels, entry, platform_target=lock['target'])
    return wheels


def install(root):
    rm.require_windows()
    root = f.initialize(root)
    with rm.mutex(root) as p:
        if rm.pointer(p)['active']:
            return
        spec = json.loads((f.HERE / 'config/online-install.json').read_bytes())
        lock = spec['lock']
        key = rm.digest(lock)
        review = rm.review_catalog().get(key)
        if not review:
            raise f.Blocked('UNREVIEWED_DEPENDENCIES')
        entry = {k: review[k] for k in ('version', 'filename', 'sha256')}
        target = p / 'wheelhouses' / key
        target.parent.mkdir(exist_ok=True)
        if not target.exists():
            with tempfile.TemporaryDirectory(dir=p, prefix='setup-') as tmp:
                prepare(spec, Path(tmp), entry).rename(target)
        rm.validate_lock(lock, target, entry, platform_target=lock['target'])
        rm.install_locked(root, p, lock, target, key)
        rm.select(p, key)


if __name__ == '__main__':
    if sys.argv[1:] != ['--install-reviewed']:
        raise SystemExit(2)
    install(Path(f.DEFAULT_ROOT))
