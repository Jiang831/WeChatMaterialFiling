import hashlib,tempfile,unittest,sys,json,os,subprocess
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from target_publish import publish,relative_blob,copy_one
from collection_core import CoreError,Rule
from rule_store import RuleStore
from full_media import MediaPolicy,IMAGE_QUALITIES
from scan_recovery import RecoveryCollector
from adapter import Message,Result

class TargetPublishTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.base=Path(t.name);self.root=self.base/'runtime';self.target=self.base/'target';self.target.mkdir()
        self.store=RuleStore(self.root);self.rule=self.store.create(dict(account='a',chat='g@chatroom',display_name='design',destination=r'C:\Archive\Test'));self.pilot=self.root/'work/configured-pilot';self.c=RecoveryCollector(self.pilot,self.rule,'wx');self.addCleanup(self.c.close);self.c.save_policy(MediaPolicy('local_high','prefer_high'))
    def add(self,i=1,data=b'abc',kind='image',quality=None):
        ext={'image':'.jpg','video':'.mp4','file':'.zip'}[kind];p=self.pilot/'staging'/f'{i}{ext}';p.write_bytes(data)
        r=Rule(self.rule.rule_id,'a','g@chatroom');m=Message('a','g@chatroom','s',i,i,kind,None,1767225600)
        q=quality or {'image':IMAGE_QUALITIES['mid'],'video':'video_cache_decoded','file':'attachment_message_md5_size'}[kind]
        v=Result('message_metadata_verified' if kind=='file' else 'local_media_verified',q,str(p),hashlib.sha256(data).hexdigest(),len(data),original_name='original'+ext)
        return self.c.process(r,m,v)
    def go(self,**kw):return publish(self.root,self.pilot,self.rule,destination=self.target,approved=True,**kw)
    def test_private_stage_cleanup_preserves_lookalikes(self):
        old=self.target/'.wmf-publish-existing.tmp'
        old.write_bytes(b'user')
        src=self.base/'file'
        src.write_bytes(b'abc')
        dst=self.target/'final.jpg'
        h=hashlib.sha256(b'abc').hexdigest()
        with patch('target_publish.shutil.copyfileobj',lambda i,o:o.write(b'xyz')):
            with self.assertRaises(CoreError):
                copy_one(src,dst,h,3)
        self.assertEqual(list(self.target.iterdir()),[old])
        self.assertEqual(copy_one(src,dst,h,3),'published')
        self.assertEqual(dst.read_bytes(),b'abc')
        self.assertEqual(old.read_bytes(),b'user')
        self.assertEqual(set(self.target.iterdir()),{old,dst})
    def test_mixed_repeat(self):
        for i,k in enumerate(('image','video','file'),1):self.add(i,bytes([i]),k)
        self.assertEqual(self.go()['counts'],{'published':3});self.assertEqual(self.go()['counts'],{'already_present':3});self.assertEqual(len(list(self.target.rglob('*.*'))),3)
        self.assertEqual(len(list((self.pilot/'archive').rglob('*.*'))),3)
    def test_source_changed(self):
        self.add();next((self.pilot/'archive').rglob('*.jpg')).write_bytes(b'xyz');self.assertEqual(self.go()['counts'],{'failed':1});self.assertFalse(list(self.target.rglob('*.jpg')))
    def test_existing_conflict(self):
        self.add();self.go();p=next(self.target.rglob('*.jpg'));p.write_bytes(b'bad');self.assertEqual(self.go()['counts'],{'failed':1});self.assertEqual(p.read_bytes(),b'bad')
    def test_approval(self):
        with self.assertRaisesRegex(CoreError,'APPROVAL'):publish(self.root,self.pilot,self.rule,destination=self.target)
    def test_no_files(self):self.assertEqual(self.go()['status'],'NO_ELIGIBLE_FILES')
    def test_stricter_policy(self):
        self.add();self.c.save_policy(MediaPolicy());self.assertEqual(self.go()['counts'],{'policy_skipped':1});self.assertFalse(list(self.target.rglob('*.jpg')))
    def test_layout_conflict(self):
        self.rule=self.store.edit(self.rule.rule_id,1,{'display_name':'new'})
        with self.assertRaisesRegex(CoreError,'MIGRATION_REQUIRED'):self.go()
    def test_target_overlap(self):
        with self.assertRaisesRegex(CoreError,'OVERLAPS'):publish(self.root,self.pilot,self.rule,destination=self.root,approved=True)
    def test_default_pilot_target(self):self.assertEqual(publish(self.root,self.pilot,self.rule,destination=self.pilot/'archive',approved=True)['status'],'ALREADY_PILOT_DESTINATION')
    def test_unsupported_target(self):
        self.add()
        with patch('target_publish.probe',return_value={'status':'PUBLICATION_UNSUPPORTED'}):self.assertEqual(self.go()['status'],'TARGET_UNSUPPORTED')
        self.assertFalse(list(self.target.rglob('*.jpg')))
    def test_escape_path(self):
        for s in ('../x','archive/../x','archive/a/图片/date/a.jpg',f'archive/group-{self.rule.rule_id}/图片/../a.jpg'):
            with self.assertRaises(CoreError):relative_blob(s,self.rule.rule_id)
    def test_symlink(self):
        self.add();src=next((self.pilot/'archive').rglob('*.jpg'));rel=src.relative_to(self.pilot/'archive');d=self.target/rel.parts[0]
        outside=self.base/'external'
        outside.mkdir()
        junction=False
        try:
            d.symlink_to(outside,target_is_directory=True)
        except OSError as exc:
            if os.name!='nt' or getattr(exc,'winerror',None) not in (5,1314):raise
            # Real directory junction exercises the same production path guard without administrator rights.
            result=subprocess.run(['cmd.exe','/d','/c','mklink','/J',str(d.relative_to(self.base)),outside.name],
                                  cwd=self.base,capture_output=True)
            self.assertEqual(result.returncode,0,(result.stdout+result.stderr).decode('mbcs',errors='replace'))
            junction=True
            self.assertTrue(d.is_junction());print(f'Windows: symlink creation returned WinError {exc.winerror}; tested an actual directory junction.')
        try:
            self.assertEqual(self.go()['counts'],{'failed':1});self.assertEqual(list(outside.iterdir()),[])
        finally:
            if junction:d.rmdir()
            else:d.unlink()
    def test_report_privacy(self):
        self.add();s=json.dumps(self.go());self.assertNotIn(str(self.root),s);self.assertNotIn(self.rule.rule_id,s)
    def test_pending_not_published(self):
        from collection_pilot import pending
        self.c.process(Rule(self.rule.rule_id,'a','g@chatroom'),Message('a','g@chatroom','s',1,1,'file',None),pending('MEDIA_NOT_AVAILABLE'));self.assertEqual(self.go()['status'],'NO_ELIGIBLE_FILES')
    def test_restart_after_publish(self):
        self.add();self.go();self.assertEqual(self.go()['counts']['already_present'],1)

class AppEvidenceTests(unittest.TestCase):
    def test_unknown_codes_remain_unknown(self):
        from full_media import app_type_evidence
        from types import SimpleNamespace
        for t in (51,53,87):
            e=app_type_evidence(SimpleNamespace(),{'local_type':(t<<32)|49,'content':f'<msg><appmsg><type>{t}</type></appmsg></msg>'})
            self.assertEqual(e,{'classification':'unknown','wrapped':t,'xml_types':[t]})
    def test_conflicting_xml_remains_conflict(self):
        from full_media import app_type_evidence
        from types import SimpleNamespace
        e=app_type_evidence(SimpleNamespace(),{'local_type':(53<<32)|49,'content':'<appmsg><type>6</type></appmsg>'})
        self.assertEqual(e['classification'],'conflict');self.assertEqual(e['xml_types'],[6])
