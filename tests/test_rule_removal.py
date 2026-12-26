import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from product_bridge import MARKER, MARKER_VALUE
from collection_core import digest, CoreError, SCHEMA
from product_service import Store, handle
from rule_store import RuleStore
from r4e4_events import Journal,run_dir
import r4d_archive


class Removal(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/'root'
        self.base=Path(tmp.name)/'dest'
        self.base.mkdir()
        self.rules=RuleStore(self.root)
        self.service=Store(self.root,Path(tmp.name)/'private')
        self.a,self.b,self.c=[self.create(x,y) for x,y in [('u','1'),('u','2'),('v','1')]]
        self.pilot=self.root/'work'/'configured-pilot'
        self.pilot.mkdir(exist_ok=True)
        (self.pilot/MARKER).write_text(MARKER_VALUE)
        self.db=self.pilot/'configured.db'
        self.file=self.base/'owned'
        self.internal=self.pilot/'archive'/self.a.rule_id/'file'
        self.internal.parent.mkdir(parents=True)
        self.internal.write_bytes(b'abc')
        with closing(sqlite3.connect(self.db)) as db,db:
            db.executescript(SCHEMA)
            r4d_archive.init(db)
            db.execute('insert into rules values(?,?)',(self.a.rule_id,'sig'))
            db.execute('insert into blobs values(?,?,?,?)',(self.a.rule_id,digest(self.internal),self.internal.relative_to(self.pilot).as_posix(),3))
            for rule,f in [(self.a,self.file),(self.a,self.base/'shared'),(self.b,self.base/'shared'),(self.a,self.base/'edited')]:
                f.write_bytes(f.name.encode())
                db.execute("INSERT INTO r4d_publications VALUES(?,?,?,1,?,'saved','now')",(rule.rule_id,digest(f),str(f),f.stat().st_size))
        (self.base/'edited').write_bytes(b'def')
        with closing(sqlite3.connect(self.root/'data/state.db')) as db,db:
            for r in (self.a,self.b,self.c):
                db.execute('insert into scan_state values(?,?,?,123)',(r.account,r.chat,r.rule_id))
        for tid,rules in [('1'*32,[self.a,self.b]),('2'*32,[self.a])]:
            folder=run_dir(self.root,tid)
            folder.mkdir(parents=True)
            with self.service.conn() as db:
                db.execute("insert into tasks values(?, 'scope', 'completed',1,'now',null,0)",(tid,))
                db.execute('insert into task_snapshots values(?,?)',(tid,json.dumps(dict(rules=[x.as_dict() for x in rules]))))
            for i,x in enumerate(rules,1):Journal(folder,tid).emit('rule_start',rule_index=i,rule_count=len(rules),label=x.display_name)
        self.plan=self.call(mode='preview')
        self.assertEqual(self.plan['count'],2)
        self.assertEqual(self.plan['skipped'],2)

    def create(self,x,y):
        return self.rules.create(dict(account=x,chat=y+'@chatroom',display_name=x+y,destination=str(self.base)))

    def call(self,**q):
        return handle(self.service,dict(command='legacy',request=dict(command='delete',rule_id=self.a.rule_id,revision=1,**q)))

    def apply(self):
        return self.call(mode='deep',approved=True,token=self.plan['token'])

    def test_reset(self):
        result=self.apply()
        self.assertTrue((Path(result['backup'])/'main.db').exists())
        self.assertFalse(self.file.exists())
        self.assertFalse(self.internal.exists())
        self.assertTrue((self.base/'shared').exists())
        self.assertTrue((self.base/'edited').exists())
        self.assertCountEqual(self.rules.list(True),[self.b,self.c])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('select rule_id from r4d_publications').fetchall(),[(self.b.rule_id,)])
            self.assertEqual(db.execute('select * from blobs').fetchall(),[])
        with closing(sqlite3.connect(self.root/'data/state.db')) as db:
            self.assertCountEqual(db.execute('select rule_id from scan_state').fetchall(),[(self.b.rule_id,),(self.c.rule_id,)])
        self.assertEqual(len(self.service.tasks()),1)
        events=Journal(run_dir(self.root,'1'*32),'1'*32).read(0)['events']
        self.assertEqual([(e['rule_index'],e['label']) for e in events],[(1,'u2')])
        self.assertNotEqual(self.create('u','1').rule_id,self.a.rule_id)

    def test_changed(self):
        self.file.write_bytes(b'xyz')
        with self.assertRaises(CoreError):self.apply()
        self.assertTrue(self.file.exists())

    def test_rollback(self):
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("create trigger fail before delete on blobs begin select raise(abort,'stop'); end")
        with self.assertRaises(sqlite3.Error):self.apply()
        self.assertTrue(self.file.exists())
        self.assertTrue(self.internal.exists())
        self.assertEqual(len(self.service.tasks()),2)
        self.assertEqual(len(Journal(run_dir(self.root,'1'*32),'1'*32).read(0)['events']),2)

    def test_approval(self):
        with self.assertRaises(CoreError):self.call(mode='deep',token=self.plan['token'])
        self.assertTrue(self.file.exists())

    def test_simple(self):
        self.call(approved=True)
        self.assertTrue(self.file.exists())
        self.assertTrue(self.internal.exists())
        self.assertEqual(len(self.service.tasks()),2)


    def test_prior_removed_rule(self):
        old_id=self.a.rule_id
        self.call(approved=True)
        self.a=self.create('u','1')
        self.plan=self.call(mode='preview')
        self.apply()
        self.assertNotIn(old_id,[x.rule_id for x in self.rules.list(True)])
        self.assertFalse(self.internal.exists())
        self.assertCountEqual(self.rules.list(True),[self.b,self.c])

    def test_revision(self):
        self.rules.edit(self.a.rule_id,1,dict(display_name='changed'))
        with self.assertRaises(CoreError):self.apply()
        self.assertTrue(self.file.exists())

    def test_empty(self):
        self.a=self.create('u','3')
        self.plan=self.call(mode='preview')
        self.assertEqual(self.plan['count'],0)
        self.apply()
        self.assertEqual(len(self.rules.list()),3)
        self.assertTrue(self.internal.exists())
