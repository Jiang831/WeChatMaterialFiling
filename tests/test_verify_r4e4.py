import io
import json
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from verify_r4e4 import (ACTION, ARTIFACTS, BASELINE, SOURCE_MANIFEST, WRAPPERS, assemble_candidate,check_action_export,
                        regress, sha256_file, verify_candidate, release_inventory)


class QuickerExportTests(unittest.TestCase):
    def setUp(self):
        self.action=json.loads((Path(__file__).resolve().parents[1]/ACTION).read_text(encoding='utf-8-sig'))

    def test_candidate_routes_and_obsolete_notification_input(self):
        self.assertEqual(check_action_export(self.action),dict(status='STATIC_PASS',entries=5,notifications=4,executed=False))
        notice=next(s for item in self.action['OperationPayload']['Steps'] for s in item.get('IfSteps',[])
                    if s['StepRunnerKey']=='sys:notify')
        notice['InputParams']['style']={'Value':'Default'}
        with self.assertRaisesRegex(ValueError,'notification'):check_action_export(self.action)

    def test_refuse_wrong_default_or_menu_entry(self):
        options=self.action['Options']
        menu=options['ContextMenuData']
        options['ContextMenuData']=menu.replace('|groups','|home')
        with self.assertRaisesRegex(ValueError,'menu'):check_action_export(self.action)
        options['ContextMenuData']=menu
        for step in self.action['OperationPayload']['Steps']:
            if step['StepRunnerKey']=='sys:csscript':
                p=step['InputParams']['script']
                p['Value']=p['Value'].replace('command="collect"','command="home"')
        with self.assertRaisesRegex(ValueError,'launcher'):check_action_export(self.action)


class WindowsRegressionEvidenceTests(unittest.TestCase):
    def check_suite(self, methods, names=('test_kept',)):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            (project / 'config').mkdir()
            (project / BASELINE).write_text(
                ''.join(f'test_wmf_evidence_fixture.Cases.{name}\n' for name in names), encoding='utf-8')
            (project / 'tests').mkdir()
            (project / 'tests' / 'test_wmf_evidence_fixture.py').write_text(
                'import unittest\nclass Cases(unittest.TestCase):\n' + methods, encoding='utf-8')
            # Each synthetic fixture has the same module name and a different source path.
            import sys
            try:
                return regress(project, io.StringIO())
            finally:
                sys.modules.pop('test_wmf_evidence_fixture', None)
                sys.path.remove(str(project / 'tests'))

    def test_accepts_added_test(self):
        summary = self.check_suite(' def test_kept(self): pass\n def test_added(self): pass\n')
        self.assertEqual((summary['status'], summary['baseline'], summary['ran']), ('PASS', 1, 2))

    def test_replacing_a_baseline_case_does_not_pass_at_same_count(self):
        summary = self.check_suite(' def test_added(self): pass\n')
        self.assertEqual((summary['status'], summary['ran']), ('FAIL', 1))
        self.assertEqual(summary['missing'], ['test_wmf_evidence_fixture.Cases.test_kept'])

    def test_skip_failure_and_error_are_reported(self):
        summary = self.check_suite(' def test_kept(self): self.skipTest("fixture")\n'
                                   ' def test_fail(self): self.fail("fixture")\n'
                                   ' def test_error(self): raise ValueError("fixture")\n')
        self.assertEqual(summary['status'], 'FAIL')
        self.assertEqual([summary[key] for key in ('ran', 'skipped', 'failures', 'errors')], [3, 1, 1, 1])


def release_tools():
    original = sys.path[:]
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
        import build_release_payload
        import stage_candidate
        return build_release_payload, stage_candidate
    finally:
        sys.path[:] = original


class ReleaseAssemblyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tool, _ = release_tools()

    def test_signed_build_requires_separate_approval(self):
        for kwargs in ({'signed_product': self.root / 'WMF.Product.exe'}, {'signed_sha256': '0'*64}):
            with self.assertRaisesRegex(ValueError, 'Supply both'):
                self.tool.prepare(*([self.root]*4), **kwargs)

    def test_only_certificate_and_checksum_may_change_before_native_trust_check(self):
        raw = bytearray(513)
        raw[:2] = b'MZ'
        struct.pack_into('<I', raw, 60, 128)
        raw[128:132] = b'PE\0\0'
        raw[152:154] = b'\x0b\x02'
        original = self.root / 'unsigned'
        original.write_bytes(raw)
        signed = self.root / 'signed'
        raw.extend(bytes(7) + b'fixture!')
        struct.pack_into('<II', raw, 152+144, 520, 8)
        struct.pack_into('<I', raw, 152+64, 37)
        signed.write_bytes(raw)
        self.tool.check_signed_copy(original, signed, sha256_file(original))
        raw[500] = 12
        signed.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.tool.check_signed_copy(original, signed, sha256_file(original))

    def test_pack_rejects_wrong_pin_and_changed_file_without_creating_output(self):
        folder = self.root / 'payload'
        folder.mkdir()
        public = self.root / 'test.der'
        public.write_bytes(b'fixture')
        signature = self.root / 'release.sig'
        signature.write_bytes(bytes(256))
        output = self.root / 'result.zip'
        (folder / 'release.json').write_text(json.dumps({'files': {'x': '0'*64}}))
        (folder / 'x').write_bytes(b'changed')
        for pin, reason in [('1'*64, 'PIN_MISMATCH'), (sha256_file(public), 'digest changed')]:
            with self.assertRaisesRegex(ValueError, reason):
                self.tool.pack(folder, signature, output, public_key=public, publisher_key_sha256=pin)
            self.assertFalse(output.exists())
            self.assertFalse(list(self.root.glob('wmf-release-build-*')))


class CandidateTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)
        self.project=self.base/'带 空格的工程'
        entries=(BASELINE,'src/ProductUI/Entry.cs')
        for name in (*entries,*WRAPPERS):
            path=self.project/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(name.encode())
        source_manifest=self.project/SOURCE_MANIFEST
        source_manifest.write_text(json.dumps({'version':'S4-R4-D-DEV4',
            'files':[{'path':n,'sha256':sha256_file(self.project/n)} for n in entries]}),encoding='utf-8')
        self.source=sha256_file(source_manifest)
        for name in (ACTION,'OpenProductS4.cmd'):
            (self.project/name).write_text(self.source+sha256_file(self.project/'StartProductR4.ps1'),encoding='utf-8')
        (self.project/'private-runtime.db').write_text('must not be packaged',encoding='utf-8')

    def build(self,folder,change=False):
        evidence=self.base/folder
        built=evidence/'publish'
        built.mkdir(parents=True)
        for name in (*ARTIFACTS,'WMF.Product.pdb'):
            (built/name).write_bytes(name.encode())
        (built/'coreclr.dll').write_bytes(b'fixture')
        verified=release_inventory(built)
        if change:
            (built/'coreclr.dll').write_bytes(b'changed')
        result=assemble_candidate(self.project,evidence,{'source':{'sha256':self.source},'runtime_files':{'app':verified},
            'windows_publish':{'artifact_sha256':{name:sha256_file(built/name) for name in ARTIFACTS}}})
        return evidence/result['filename'],result

    def test_runtime_change_after_verification_blocks_candidate(self):
        with self.assertRaisesRegex(ValueError,'inventory changed'):
            self.build('changed',change=True)

    def test_selection_checks_prepared_files_and_preserves_pointer(self):
        manage = release_tools()[1].manage
        package, result = self.build('switch')
        store = self.base / 'store'
        digest = result['sha256']
        manage(store, 'stage', digest, package)
        selected = manage(store, 'select', digest)
        tree = Path(selected['package']['prepared_directory'])
        next(tree.rglob('WMF.Product.dll')).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'digest mismatch'):
            manage(store, 'select', digest)
        status = manage(store, 'status')
        self.assertEqual((status['current'], status['previous']), (digest, None))

    def test_pillow_inventory_excludes_caches(self):
        for name in ('PIL/__init__.py','PIL/__pycache__/test.pyc','pillow-1.dist-info/METADATA','other.py'):
            path=self.base/name
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_bytes(b'fixture')
        self.assertEqual(set(release_inventory(self.base,pillow=True)),{'PIL/__init__.py','pillow-1.dist-info/METADATA'})

    def test_candidate_rebuild_is_deterministic_and_has_no_ambient_files(self):
        path,first=self.build('first')
        _,second=self.build('second')
        self.assertEqual(first,second)
        self.assertEqual(first,verify_candidate(path))
        with zipfile.ZipFile(path) as archive:
            self.assertFalse(any(name.endswith(('.db','.pdb')) for name in archive.namelist()))
            meta=json.loads(archive.read('candidate-manifest.json'))
            self.assertEqual(meta['release_decision'],'RELEASE_BLOCKED')
            self.assertIn(meta['publish_cache']+'/files.json',archive.namelist())

    def test_candidate_rejects_extra_members_even_with_an_updated_outer_digest(self):
        path,_=self.build('tamper')
        with zipfile.ZipFile(path,'a') as archive:
            archive.writestr('untracked.txt','changed')
        with self.assertRaisesRegex(ValueError,'ZIP digest mismatch'):
            verify_candidate(path)
        with self.assertRaisesRegex(ValueError,'manifest or file list'):
            verify_candidate(path,expected_digest=sha256_file(path))
