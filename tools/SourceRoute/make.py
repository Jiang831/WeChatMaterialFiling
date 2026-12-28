"""Prepare an offline source/prebuilt/action release bundle without modifying the installed action."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
HOME = r'C:\Jzh.software\WeChatMaterialFiling'
DEFAULT_VERSION = '2.0.15'
digest = lambda data: hashlib.sha256(data).hexdigest()


def _pack_prebuilt(publish_dir, dest_zip):
    publish_dir = Path(publish_dir).resolve()
    if not publish_dir.is_dir():
        raise ValueError(f'prebuilt directory not found: {publish_dir}')
    members = {}
    for path in sorted(publish_dir.rglob('*')):
        if path.is_symlink():
            raise ValueError(f'symlink in prebuilt directory: {path}')
        if not path.is_file() or path.suffix.lower() == '.pdb':
            continue
        rel = path.relative_to(publish_dir).as_posix()
        if rel == 'files.json':
            continue
        members[rel] = path.read_bytes()
    if 'WMF.Product.exe' not in members or 'WMF.Product.dll' not in members:
        raise ValueError('prebuilt directory missing WMF.Product.exe or WMF.Product.dll')
    files_json = json.dumps({k.replace('/', '\\'): digest(v) for k, v in sorted(members.items())},
                            separators=(',', ':')).encode('utf-8')
    index_sha = digest(files_json)
    with zipfile.ZipFile(dest_zip, 'x') as z:
        for rel in sorted(members):
            z.writestr(zipfile.ZipInfo(rel), members[rel], compress_type=zipfile.ZIP_DEFLATED)
        z.writestr(zipfile.ZipInfo('files.json'), files_json, compress_type=zipfile.ZIP_DEFLATED)
    return digest(dest_zip.read_bytes()), index_sha


def _inspect_prebuilt_zip(zip_path):
    zip_path = Path(zip_path).resolve()
    if not zip_path.is_file():
        raise ValueError(f'prebuilt zip not found: {zip_path}')
    with zipfile.ZipFile(zip_path) as z:
        names = set(z.namelist())
        if 'files.json' not in names or 'WMF.Product.exe' not in names or 'WMF.Product.dll' not in names:
            raise ValueError('prebuilt zip missing files.json or product binaries')
        files_json = z.read('files.json')
        index = json.loads(files_json)
        actual = {n.replace('/', '\\'): digest(z.read(n)) for n in names if n != 'files.json'}
        if actual != index:
            raise ValueError('prebuilt zip files.json hash mismatch')
    return digest(zip_path.read_bytes()), digest(files_json)


def make(out, repository='Jiang831/WeChatMaterialFiling', *, version=DEFAULT_VERSION,
         prebuilt_dir=None, prebuilt_zip=None):
    if not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9_-]+', repository):
        raise ValueError('invalid repository')
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
        raise ValueError('invalid version')
    if prebuilt_dir and prebuilt_zip:
        raise ValueError('specify at most one of prebuilt_dir and prebuilt_zip')
    out.mkdir(parents=True, exist_ok=False)
    index = json.loads((ROOT / 'DEV4.source-manifest.json').read_bytes())
    extra = (ROOT / 'tools/development-files.txt').read_text('utf8').splitlines()
    omit = {'AGENTS.md', 'ExportEvidence.cmd', 'ExportOfficialSource.cmd',
            'quicker/PersonalTrial.cs', 'tools/prepare_personal.py'}
    extra = [s for s in extra if s and s not in omit]
    action_name = 'quicker/WMF_2.0_S4_R4D_DEV4.v2.json'
    names = set(extra + [i['path'] for i in index['files']] + [action_name,
        'StartProductR4.ps1', 'DEV4.source-manifest.json', 'OpenProductS4.cmd', 'README-E4D.md'])
    names.update('tools/SourceRoute/' + s for s in ['Install.cs', 'Setup.cs', 'Location.cs', 'Native.cs', 'make.py', 'Checks.cs', 'Guide.md', 'SourceRoute.csproj'])
    names.add('LICENSE')
    files = {}
    for name in sorted(names):
        if not re.fullmatch('[A-Za-z0-9_./-]+', name) or any(p in ('', '.', '..') for p in name.split('/')):
            raise ValueError(name)
        source = ROOT / name
        if source.resolve() != source or name in omit:
            raise ValueError(name)
        files[name] = source.read_bytes()
    for item in index['files']:
        if digest(files[item['path']]) != item['sha256'].lower():
            raise ValueError(item['path'])
    files['tools/development-files.txt'] = ('\n'.join(extra) + '\n').encode()
    files['README.md'] = files['tools/SourceRoute/Guide.md']
    files['source-files.json'] = json.dumps({k: digest(v) for k, v in files.items()}, sort_keys=True).encode()
    package = out / 'WMF-source.zip'
    with zipfile.ZipFile(package, 'x') as z:
        for k, v in files.items():
            z.writestr(zipfile.ZipInfo(k), v, compress_type=zipfile.ZIP_DEFLATED)
    pin = digest(package.read_bytes())

    prebuilt_pin = ''
    prebuilt_index = ''
    if prebuilt_dir:
        prebuilt_out = out / 'WMF-product-win-x64.zip'
        prebuilt_pin, prebuilt_index = _pack_prebuilt(prebuilt_dir, prebuilt_out)
    elif prebuilt_zip:
        prebuilt_pin, prebuilt_index = _inspect_prebuilt_zip(prebuilt_zip)
        (out / 'WMF-product-win-x64.zip').write_bytes(Path(prebuilt_zip).read_bytes())

    action = json.loads(files[action_name])
    pre, main = [s['InputParams']['script'] for s in action['OperationPayload']['Steps']
                 if s['StepRunnerKey'] == 'sys:csscript' and not s.get('Disabled')]
    old = r'@"C:\Jzh.software\WMF-2.0-E4D-Candidate"'
    location = files['tools/SourceRoute/Location.cs'].decode('utf-8-sig').replace('__HOME__', HOME).replace('__ZIP__', pin)
    setup = (files['tools/SourceRoute/Setup.cs'].decode('utf-8-sig')
             .replace('__REPOSITORY__', repository)
             .replace('__VERSION__', version)
             .replace('__PREBUILT_ZIP__', prebuilt_pin)
             .replace('__PREBUILT_INDEX__', prebuilt_index))
    pre['Value'] = pre['Value'].replace(' public static void Exec(', location + '\n public static void Exec(')
    pre['Value'] = pre['Value'].replace(old[:-1] + '\\"', 'Path.Combine(Versions,"' + pin + '")+Path.DirectorySeparatorChar')
    # The existing notify branch is guarded by wm_ui_visible == false.
    gate = action['OperationPayload']['Steps'][1]
    marker = '  c.SetVarValue("wm_ui_visible",false);'
    if (gate['InputParams']['condition']['Value'] != '$= {wm_ui_visible} == false' or
        gate['IfSteps'][0]['StepRunnerKey'] != 'sys:notify' or pre['Value'].count(marker) != 1):
        raise ValueError('unexpected startup notification contract')
    pre['Value'] = pre['Value'].replace(' public static void Exec(', """
 internal static bool SilentEntry(object value){
    var entry=(Convert.ToString(value)??"").Trim();
    return entry=="" || entry=="collect";
 }
 public static void Exec(""").replace(marker, """
  if(SilentEntry(c.GetVarValue("quicker_in_param"))){
   c.SetVarValue("wm_ui_visible",true);
   return;
  }
""" + marker)
    helper = files['tools/SourceRoute/Install.cs'].decode('utf-8-sig').replace('__ZIP__', pin).replace('__INDEX__', digest(files['source-files.json']))
    helper = helper.replace('__LOCATION__', location).replace('__SETUP__', setup)
    route = files['tools/SourceRoute/Native.cs'].decode('utf-8-sig')
    route = route.replace('__PYTHON_RUNTIME__', files['src/Launcher/PythonRuntime.cs'].decode('utf-8-sig'))
    route = route.replace('__INSTALL__', helper).replace('__MANIFEST__', digest(files['DEV4.source-manifest.json']).upper())
    if 'powershell' in route.lower() or '__ZIP__' in route or '__HOME__' in route or '__VERSION__' in route or '__PREBUILT_ZIP__' in route:
        raise ValueError('invalid launch route')
    action['OperationPayload']['Steps'][6]['IfSteps'][0]['InputParams']['msg']['Value'] = '微信素材整理：已取消，未执行收集。'
    if action['Id'] != 'a5cde030-ad78-41e0-8ca8-78a2cbc2a04f' or [
        s.rsplit('|', 1)[-1] for s in action['Options']['ContextMenuData'].splitlines()
    ] != ['environment', 'update', 'open', 'groups']:
        raise ValueError('action identity or menu changed')
    if HOME not in pre['Value'] or HOME not in route or 'EnsureSource(_=>selected,Obtain);' not in route or pin not in pre['Value'] or any(
        digest(files[k]).upper() not in route.upper() for k in ['DEV4.source-manifest.json']):
        raise ValueError('unmatched bootstrap')
    main['Value'] = route
    action['Presentation'].update(
        Title='微信素材整理 2.0',
        Description=('首次点击引导添加群聊，设置后默认收集新素材。右键可更改左键功能与收集范围。' +
                     ('附带预编译包，免装 .NET SDK 校验启动。' if prebuilt_pin else '首次运行确认后在本机编译。')))
    action['Options']['ContextMenuData'] = "[fa:Light_Download:#16A085]收集新素材|collect\n[fa:Light_Users:#16A085]收集工作台|groups\n[fa:Light_FolderOpen:#F39C12]查找群聊|open\n[fa:Light_CheckSquare:#8B5CF6]左键功能与收集范围…|preferences\n[fa:Light_Cog:#3498DB]环境维护|environment\n[fa:Light_SyncAlt:#E76F51]微信读取组件|update"
    raw = json.dumps(action, ensure_ascii=False, indent=2).encode()
    if b'E4D-Candidate' in raw or b'ExecutionPolicy' in raw:
        raise ValueError('old binding or policy override')
    (out / 'WMF-source.v2.json').write_bytes(raw)
    checksums = [pin + '  WMF-source.zip']
    if prebuilt_pin:
        checksums.append(prebuilt_pin + '  WMF-product-win-x64.zip')
    checksums.append(digest(raw) + '  WMF-source.v2.json')
    (out / 'SHA256SUMS.txt').write_text('\n'.join(checksums) + '\n', encoding='ascii')
    print(pin, len(files), prebuilt_pin or 'source-only')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='Generate WMF release bundle')
    ap.add_argument('output', type=Path)
    ap.add_argument('repository', nargs='?', default='Jiang831/WeChatMaterialFiling')
    ap.add_argument('--version', default=DEFAULT_VERSION)
    ap.add_argument('--prebuilt-dir', type=Path)
    ap.add_argument('--prebuilt-zip', type=Path)
    args = ap.parse_args()
    make(args.output, args.repository, version=args.version,
         prebuilt_dir=args.prebuilt_dir, prebuilt_zip=args.prebuilt_zip)
