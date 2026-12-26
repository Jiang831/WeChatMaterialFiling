import pathlib, sys, tempfile, unittest, subprocess, shutil
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
import foundation as f
import runtime_manager as m
import acceptance

class A1Tests(unittest.TestCase):
    def test_failed_subprocess_retains_stderr(self):
        with tempfile.TemporaryDirectory() as d:
            log=pathlib.Path(d)/'pip.log'
            with patch.object(m.subprocess,'run',return_value=subprocess.CompletedProcess([],1,b'output',b'No matching distribution')):
                with self.assertRaisesRegex(f.Blocked,'SUBPROCESS_FAILED_1'):
                    m.run(['python'],log_path=log)
            self.assertIn(b'No matching distribution',log.read_bytes())
    def test_build_and_strict_modes(self):
        for build in (False,True):
            with tempfile.TemporaryDirectory() as d:
                root=f.initialize(pathlib.Path(d)/'root')
                upstream=root/'runtime/upstream'/f.LOCK['candidate']['filename']; upstream.write_bytes(b'test')
                def fake_run(args,**kwargs):
                    self.assertIn('wheel' if build else 'download',args)
                    self.assertEqual('--only-binary=:all:' in args,not build)
                    dest=pathlib.Path(args[args.index('--wheel-dir' if build else '--dest')+1]); shutil.copyfile(upstream,dest/upstream.name)
                    self.assertEqual(kwargs['log_path'],root/'logs/WMF_dependency_prepare_local.log')
                with patch.object(m,'require_windows'),patch.object(f,'sha',return_value=f.LOCK['candidate']['sha256']),patch.object(m.venv.EnvBuilder,'create') as create,patch.object(m,'run',side_effect=fake_run),patch.object(m,'lock_wheels',return_value={'wheels':[{}]}):
                    result=m.resolve(root,allow_source_build=build)
                    self.assertEqual(result['wheel_count'],1)
                    self.assertEqual(create.called,build)
                    self.assertFalse((root/'runtime/integration/resolve-build').exists())
    def test_cancel_does_not_resolve(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(f,'DEFAULT_ROOT',str(pathlib.Path(d)/'root')),patch.object(m,'require_windows'),patch('builtins.input',return_value=''),patch.object(m,'resolve') as resolve:
                self.assertEqual(acceptance.main(),2); resolve.assert_not_called()
    def test_explicit_build_selection(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(f,'DEFAULT_ROOT',str(pathlib.Path(d)/'root')),patch.object(m,'require_windows'),patch('builtins.input',side_effect=['BUILD','']),patch.object(m,'resolve',return_value={'lock_sha256':'a'*64,'wheel_count':1}) as resolve,patch.object(m,'install') as install:
                self.assertEqual(acceptance.main(),2); self.assertTrue(resolve.call_args.kwargs['allow_source_build']);install.assert_not_called()
