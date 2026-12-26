import contextlib, hashlib, io, json, pathlib, sqlite3, sys, tempfile, unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
import foundation as f
class Tests(unittest.TestCase):
    def test_deployment_root(self):
        home=self.root/'WeChatMaterialFiling'
        project=home/'versions'/'release'
        custom=self.root/'自选 目录'/'WeChatMaterialFiling'
        self.assertEqual(f.deployment_root(project,home),home/'state')
        legacy=self.root/'WMF-2.0'
        f.initialize(legacy)
        self.assertEqual(f.deployment_root(project,home),legacy)
        self.assertEqual(f.deployment_root(custom/'versions'/'release',home),custom/'state')
        f.initialize(home/'state')
        self.assertEqual(f.deployment_root(project,home),home/'state')
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=pathlib.Path(self.tmp.name)/'wmf'
    def tearDown(self): self.tmp.cleanup()
    def test_init(self):
        f.initialize(self.root); self.assertEqual(f.status(self.root)['db_check'],'ok');self.assertTrue(all((self.root/d).is_dir() for d in f.DIRS))
    def test_repeat_preserves_config(self):
        f.initialize(self.root);p=self.root/'data/groups.json';f.atomic_json(p,{'schema_version':1,'groups':[{'rule_id':'fixture'}]});before=p.read_bytes();f.initialize(self.root);self.assertEqual(before,p.read_bytes())
    def test_nonempty_refused(self):
        self.root.mkdir();p=self.root/'legacy.txt';p.write_text('legacy');self.assertRaises(f.Blocked,f.initialize,self.root);self.assertEqual(p.read_text(),'legacy')
    def test_wrong_anchor(self):
        self.root.mkdir();f.atomic_json(self.root/'.wmf-project.json',{'anchor':'RC6'});self.assertRaises(f.Blocked,f.initialize,self.root)
    def test_future_db_refused(self):
        f.initialize(self.root)
        with f.database(self.root) as c, c: c.execute('PRAGMA user_version=9')
        self.assertRaises(f.Blocked,f.initialize,self.root)
    def test_future_config_refused(self):
        f.initialize(self.root);p=self.root/'data/settings.json';f.atomic_json(p,{'schema_version':9});before=p.read_bytes();self.assertRaises(f.Blocked,f.initialize,self.root);self.assertEqual(before,p.read_bytes())
    def test_cross_shard_identity(self):
        f.initialize(self.root)
        with f.database(self.root) as c,c:
            for shard in ['a','b']: c.execute('INSERT INTO media_records VALUES(?,?,?,?,?,?,?)',('a','g',shard,1,0,2,'image'))
            self.assertEqual(c.execute('SELECT count(*) FROM media_records').fetchone()[0],2)
            with self.assertRaises(sqlite3.IntegrityError): c.execute('INSERT INTO media_records VALUES(?,?,?,?,?,?,?)',('a','g','a',1,0,2,'image'))
    def test_pending_foreign_key(self):
        f.initialize(self.root)
        with f.database(self.root) as c,c:
            with self.assertRaises(sqlite3.IntegrityError): c.execute('INSERT INTO pending_media VALUES(?,?,?,?,?,?,?,?,?)',('a','g','s',1,0,'r','missing',0,None))
    def test_rule_dedup_scope(self):
        f.initialize(self.root)
        with f.database(self.root) as c,c:
            for rule in ['r1','r2']: c.execute('INSERT INTO archive_records VALUES(?,?,?,?,?)',(rule,'a'*64,'a.jpg',12,'original_verified'))
            with self.assertRaises(sqlite3.IntegrityError): c.execute('INSERT INTO archive_records VALUES(?,?,?,?,?)',('r1','a'*64,'b.jpg',12,'original_verified'))
    def test_hash_mismatch_no_stage(self):
        f.initialize(self.root);p=self.root/'fake.whl';p.write_bytes(b'bad');self.assertRaises(f.Blocked,f.stage,self.root,p);self.assertEqual(f.status(self.root)['candidates'],[])
    def test_stage_fixture_and_no_activation(self):
        f.initialize(self.root);p=self.root/'fake.whl';p.write_bytes(b'fixture');entry={'version':'fixture','filename':'wechatauto_replica-fixture-py3-none-any.whl','sha256':hashlib.sha256(b'fixture').hexdigest()};f.stage(self.root,p,entry=entry);p.write_bytes(b'wrong');self.assertRaises(f.Blocked,f.stage,self.root,p,entry=entry);self.assertEqual((self.root/'runtime/upstream'/entry['filename']).read_bytes(),b'fixture');self.assertIsNone(f.status(self.root)['active_upstream'])
    def test_cache_tamper_visible(self):
        f.initialize(self.root); p=self.root/'input.whl';p.write_bytes(b'fixture');entry={'version':'fixture','filename':'wechatauto_replica-fixture-py3-none-any.whl','sha256':hashlib.sha256(b'fixture').hexdigest()};f.stage(self.root,p,entry=entry);self.assertEqual(f.status(self.root)['candidates'][0]['status'],'HASH_VERIFIED_NOT_ACTIVATED');(self.root/'runtime/upstream'/entry['filename']).write_bytes(b'tampered');self.assertEqual(f.status(self.root)['candidates'][0]['status'],'MISSING_OR_HASH_MISMATCH')
    def test_collect_blocked(self):
        f.initialize(self.root)
        with contextlib.redirect_stdout(io.StringIO()) as out: code=f.main(['--root',str(self.root),'collect'])
        self.assertEqual(code,2);self.assertEqual(json.loads(out.getvalue())['reason'],'S0_MEDIA_GATE_NOT_PASSED')
    def test_url_allowlist(self):
        f.validate_url('https://files.pythonhosted.org/file','files.pythonhosted.org')
        for url in ['http://files.pythonhosted.org/file','https://files.pythonhosted.org.evil.example/file','https://user@files.pythonhosted.org/file']:
            self.assertRaises(f.Blocked,f.validate_url,url,'files.pythonhosted.org')
    def test_environment_includes_wechat_version(self):
        with contextlib.redirect_stdout(io.StringIO()) as out: code=f.main(['environment'])
        self.assertEqual(code,0)
        data=json.loads(out.getvalue())['data']
        self.assertIn('wechat_version',data)
        self.assertTrue(data['wechat_version'] is None or isinstance(data['wechat_version'],str))
    def test_uninitialized(self): self.assertRaises(f.Blocked,f.status,self.root)
if __name__=='__main__':unittest.main()
