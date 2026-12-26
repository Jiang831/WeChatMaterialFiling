import json, logging, pathlib, sys, tempfile, unittest, warnings
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
import foundation as f
import acceptance, live_validation as lv
from adapter.core import call, diagnostic_scope, AdapterError

class A2Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=pathlib.Path(self.temp.name); self.source=self.root/'private-account'/'db.py'; self.events=[]
    def discovery(self, category=ResourceWarning, line=3450, message='unclosed file private-secret', source=None):
        def list_accounts():
            warnings.warn_explicit(message,category,str(source or self.source),line)
            return ['sample']
        return list_accounts
    def test_exact_known_warning_allowed(self):
        for line in (3450,3453):
            with diagnostic_scope(self.events,self.source):
                self.assertEqual(call(self.discovery(line=line)),['sample'])
        self.assertTrue(all(e['disposition']=='recorded' for e in self.events))
        self.assertNotIn('private',json.dumps(self.events))
    def test_other_resource_warning_blocked(self):
        with diagnostic_scope(self.events,self.source):
            with self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING'):call(self.discovery(line=3449))
            with self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING'):call(self.discovery(source=self.root/'other'/'db.py'))
            with self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING'):call(self.discovery(message='different resource warning'))
    def test_no_exception_outside_verified_scope(self):
        with self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING'):call(self.discovery())
    def test_wrong_category_blocked(self):
        with diagnostic_scope(self.events,self.source):
            with self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING'):call(self.discovery(category=UserWarning))
    def test_history_never_exempted(self):
        def get_messages():return self.discovery()()
        with diagnostic_scope(self.events,self.source):
            with self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING'):call(get_messages)
    def test_mixed_warning_blocked(self):
        def list_accounts():
            self.discovery()();logging.getLogger('upstream').warning('private log');return []
        with diagnostic_scope(self.events,self.source):
            with self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING'):call(list_accounts)
        self.assertEqual(self.events[0]['disposition'],'blocked');self.assertNotIn('private',json.dumps(self.events))
    def test_stderr_blocked_and_redacted(self):
        def list_accounts():print('private stderr',file=sys.stderr);return []
        with diagnostic_scope(self.events,self.source):
            with self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING'):call(list_accounts)
        self.assertTrue(self.events[0]['stderr_present']);self.assertNotIn('private',json.dumps(self.events))
    def test_actual_unclosed_file_warning_pattern(self):
        # Reproduce the two source lines with real CPython warning machinery.
        config=self.root/'private-config';config.write_text('synthetic')
        namespace={'fp':str(config)}
        exec(compile('def list_accounts():\n'+'\n'*3448+'    raw = open(fp, "r", encoding="utf-8").read(8192)\n    return [raw]\n',str(self.source),'exec'),namespace)
        with diagnostic_scope(self.events,self.source):
            self.assertEqual(call(namespace['list_accounts']),['synthetic'])
        self.assertEqual(self.events[0]['python_warnings'][0]['line'],3450)
    def test_report_contains_failure_stage_and_diagnostics(self):
        root=f.initialize(self.root/'run')
        def child(root,progress,events):
            progress['stage']='account_discovery'
            with diagnostic_scope(events,self.source):call(self.discovery(category=UserWarning))
        with patch.object(sys,'argv',['live_validation','--child','--root',str(root)]),patch.object(lv,'child',side_effect=child):
            self.assertEqual(lv.main(),2)
        r=f.load(root/'logs/WMF_S2R03_Media_Report.json')
        self.assertEqual(r['progress']['stage'],'account_discovery');self.assertEqual(r['reason'],'UPSTREAM_WARNING');self.assertEqual(r['production_gate'],'BLOCKED');self.assertEqual(r['diagnostics'][0]['operation'],'list_accounts');self.assertNotIn('private',json.dumps(r))
    def test_existing_candidate_reused(self):
        root=self.root/'run'
        with patch.object(f,'DEFAULT_ROOT',str(root)),patch.object(acceptance.rm,'require_windows'),patch.object(acceptance.rm,'pointer',return_value={'active':'a'*64}),patch.object(acceptance.rm,'resolve') as resolve,patch.object(acceptance.rm,'install') as install,patch.object(acceptance.subprocess,'call',return_value=0) as run:
            self.assertEqual(acceptance.main(),0);resolve.assert_not_called();install.assert_not_called();self.assertIn('live_validation.py',run.call_args.args[0][1])
