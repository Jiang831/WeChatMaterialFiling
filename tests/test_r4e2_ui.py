"""E2: backend query contract + static desktop integration checks (not Windows UI tests)."""
import unittest,re,json
from pathlib import Path
import test_r4d_archive as fixtures
from r4d_archive import list_records,validate_options
from collection_core import CoreError
from product_service import Store,handle

class E2QueryTests(unittest.TestCase):
    setUp=fixtures.R4DArchiveTests.setUp;add=fixtures.R4DArchiveTests.add;go=fixtures.R4DArchiveTests.go
    def test_pending_video_location_requires_bound_identity_and_no_download(self):
        import sys,scan_cli
        from types import SimpleNamespace as NS
        from unittest.mock import Mock,patch
        row=dict(type='视频',shard='s',local_id=7,sort_seq=99,create_time=1767225600,sender_username='a')
        source=dict(kind='video',sender='a',create_time=row['create_time'])
        ui=NS(wmf_verified=True,_wechat_hwnds=lambda:[1],_pid_from_hwnd=lambda h:2,_force_foreground=lambda h:True)
        guard=NS(title='群',current=lambda **kw:ui,a=NS(db=NS(get_messages=lambda *a,**kw:[row])),
                 rule=NS(account='x',chat='g'),history_video=Mock(return_value='point'))
        with patch.dict(sys.modules,{'win32gui':Mock(),'win32api':Mock()}):
            def locate(src):
                return scan_cli.locate_review(guard,('s',7,99),src,lambda:self.fail('no file lookup'),pending_review=True)
            self.assertEqual(locate(source|dict(sender='b')),'uncertain')
            guard.history_video.assert_not_called()
            self.assertEqual(locate(source),'video_history')
            self.assertTrue(guard.history_video.call_args.kwargs['locate_only'])
            guard.history_video.return_value='unmatched'
            self.assertEqual(locate(source),'ambiguous')

    def test_context_requires_relative_evidence(self):
        from scan_cli import context_offset
        self.assertFalse(context_offset({0:('a',True)}))
        self.assertFalse(context_offset({0:('a',False),1:('a',False)}))
        self.assertFalse(context_offset({0:('a',True),2:('b',True)}))
        self.assertTrue(context_offset({0:('a',True),-1:('a',False)}))
        self.assertTrue(context_offset({0:('a',False),1:('a',True)}))
        self.assertTrue(context_offset({0:('a',False),1:('b',False),2:('c',False)}))
        cards={0:('forward',False),-1:('forward',True)}
        self.assertFalse(context_offset(cards))
        self.assertFalse(context_offset(cards|{-2:('forward',False)}))
        self.assertTrue(context_offset(cards|{-2:('forward',True)}))
    def test_context_does_not_skip_sender_or_time_mismatch(self):
        from product_bridge import review_context
        from dataclasses import replace
        for i in range(1,4):self.add(i,bytes([i]))
        self.go()
        rule=replace(self.r,destination=str(self.target))
        history=[dict(shard='s',local_id=i,sort_seq=i,create_time=1767225600,sender_username='sender') for i in range(1,4)]
        self.assertEqual(set(review_context(self.pilot,rule,history,0)),{0,1,2})
        for change in (dict(sender_username='different'),dict(create_time=1767225601),dict(sort_seq=9),dict(shard='other')):
            altered=[history[0],history[1]|change,history[2]]
            self.assertEqual(set(review_context(self.pilot,rule,altered,0)),{0})
    def test_review_verified_local_asset(self):
        from product_bridge import review_file,archived_target
        from dataclasses import replace
        self.add();self.go()
        rule=replace(self.r,destination=str(self.target))
        record=list_records(self.pilot,rule)['rows'][0]
        _,source=archived_target(self.pilot,rule,record)
        path=review_file(self.pilot,rule,record,source)
        self.assertEqual(path,Path(record['path']))
        path.write_bytes(b'changed')
        self.assertIsNone(review_file(self.pilot,rule,record,source))
    def test_review_repeated_message_is_ambiguous(self):
        from product_bridge import review_file,archived_target
        from dataclasses import replace
        self.add(1,b'same');self.add(2,b'same');self.go()
        rule=replace(self.r,destination=str(self.target))
        records=list_records(self.pilot,rule)['rows']
        self.assertEqual(len(records),2)
        for record in records:
            _,source=archived_target(self.pilot,rule,record)
            self.assertIsNone(review_file(self.pilot,rule,record,source))
    def test_review_archive_identity(self):
        from product_bridge import archived_target
        self.add(1,b'abc','image');self.add(2,b'def','video');self.add(3,b'ghi','file')
        for record in list_records(self.pilot,self.r)['rows']:
            key,source=archived_target(self.pilot,self.r,record)
            self.assertEqual(key,('s',int(record['local_id']),int(record['seq'])))
            self.assertEqual(source['kind'],record['kind'])
            for field,bad in [('account','other'),('shard','other'),('local_id','9'),('seq','0'),('digest','0'*64)]:
                with self.assertRaises(CoreError):archived_target(self.pilot,self.r,record|{field:bad})
    def test_review_requires_unique_context(self):
        from scan_cli import review_alignment
        a,b=('text','first'),('text','second')
        for kind in ('image','video','card'):
            x=(kind,'');screen=[a,x,b]
            self.assertEqual(review_alignment(screen,screen,1),1)
            self.assertIsNone(review_alignment(screen,screen+screen,1))
            self.assertIsNone(review_alignment([a,x,x,b],[a,x,x,b],2))
            self.assertIsNone(review_alignment([x,x,b],[x,x,b],1))
            self.assertEqual(review_alignment(screen,[x]+screen,0),-1)
            self.assertEqual(review_alignment(screen,screen+[x],3),3)
    def test_hide_exclusions_before_pagination(self):
        self.add(1,b'abc','image');self.add(2,b'def','file')
        self.c.db.execute("UPDATE items SET state='excluded',reason='NONFILE_APP_MESSAGE' WHERE local_id=2")
        self.c.db.commit()
        for mode,key in [('materials',1),('excluded',2)]:
            result=list_records(self.pilot,self.r,limit=1,publication_filter=mode)
            self.assertEqual(result['total'],1)
            self.assertEqual(int(result['rows'][0]['local_id']),key)
        self.assertEqual(list_records(self.pilot,self.r)['total'],2)
    def test_kind_filter_before_pagination(self):
        self.add(1,b'abc','image');self.add(2,b'def','video');self.add(3,b'ghi','file');self.go()
        for k in ('image','video','file'):
            d=list_records(self.pilot,self.r,limit=1,kind_filter=k);self.assertEqual(d['total'],1);self.assertEqual(d['rows'][0]['kind'],k);self.assertEqual(d['unfiltered_total'],3)
    def test_kind_combined_with_state_and_search(self):
        self.add(1,b'abc','image');self.add(2,b'def','video');self.go()
        self.assertEqual(list_records(self.pilot,self.r,kind_filter='image',publication_filter='saved',query='sender')['total'],1)
        self.assertEqual(list_records(self.pilot,self.r,kind_filter='video',query='no-match')['total'],0)
    def test_invalid_kind_filter(self):
        with self.assertRaises(CoreError):list_records(self.pilot,self.r,kind_filter="not-a-kind")
    def test_service_passes_kind_filter(self):
        self.add(1,b'abc','image');self.add(2,b'def','video');self.go()
        result=handle(Store(self.root,self.root/'private'),{'command':'legacy','request':{'command':'records','rule_id':self.r.rule_id,'revision':self.r.revision,'kind_filter':'video'}})
        self.assertEqual(result['total'],1);self.assertEqual(result['rows'][0]['kind'],'video')
    def test_legacy_unknown_without_type_evidence(self):
        self.add(legacy=True);self.c.db.execute('DELETE FROM observed_messages');self.c.db.commit();self.assertEqual(list_records(self.pilot,self.r,kind_filter='unknown')['total'],1)

class E2StaticChecks(unittest.TestCase):
    root=Path(__file__).resolve().parents[1]
    def read(self,name):return (self.root/'src/ProductUI'/name).read_text(encoding='utf-8-sig')
    def test_wizard_compiled_and_connected(self):
        self.assertIn('GroupWizard.cs',self.read('WMF.Product.csproj'));p=self.read('Program.cs');w=self.read('GroupWizard.cs');self.assertIn('new GroupWizard',p);self.assertIn('wizard.ShowDialog(this)!=DialogResult.OK',p);self.assertIn('ReviewPage()',w);self.assertIn('已配置',w);self.assertNotIn('command="rule_create"',w)
    def test_editor_sections_and_real_preview(self):
        s=self.read('RuleLayoutEditor.cs');self.assertIn('RuleTabs sections',s);self.assertIn('sections.AddPage(tab)',s);self.assertIn('item.Visible=item==page',self.read('ProductStyle.cs'));self.assertIn('AntdUI.DatePicker',s);self.assertIn('storage.Text=picker.Text.Trim()',s);self.assertIn('预览',s);self.assertIn('draft_preview',self.read('GroupWizard.cs'))
    def test_workspace_routes_and_page_sizes(self):
        s=self.read('Program.cs');self.assertIn('ShowSubpage',s);self.assertIn('MissingPage(',s);self.assertIn('ProductStyle.PageSize',s);self.assertIn('25,50,100',self.read('ProductStyle.cs'));self.assertIn('kind_filter=kindFilter',s);self.assertIn('更多维护操作',s)
    def test_shell_revision_handshake(self):
        revision='S4-R4-D-DEV4-R4-E4-D:'
        self.assertIn(revision,self.read('InstanceRouter.cs'))
        program=self.read('Program.cs')
        self.assertIn('InstanceRouter.VersionPrefix',program)
        self.assertIn('DEV4.source-manifest.json',program)
        bootstrap=(self.root/'StartProductR4.ps1').read_text(encoding='utf-8-sig')
        self.assertIn(revision,bootstrap)
        self.assertIn('Get-FileHash -LiteralPath $sourceManifest',bootstrap)

class ForwardPlanTests(unittest.TestCase):
    def test_nested_and_direct_paths(self):
        from scan_cli import forward_plan
        for prefix in ([],[2]):
            group=[dict(position=prefix+[n],original_name=f"item{n}.pdf") for n in (2,1)]
            source=dict(forward_entries=group[:1],review_siblings=group,forward_count=2)
            self.assertEqual(forward_plan(source),(prefix+[2],['item1.pdf','item2.pdf']))
            self.assertIsNone(forward_plan(dict(source,forward_entries=group)))
            self.assertIsNone(forward_plan(dict(source,forward_count=3)))
            group[1]['original_name']='ITEM2.PDF'
            self.assertIsNone(forward_plan(source))

    def test_missing_or_mixed_paths(self):
        from scan_cli import forward_plan
        self.assertIsNone(forward_plan({}))
        for pos in ([2],[1,2,1],[0]):
            group=[dict(position=pos,original_name='report.pdf')]
            self.assertIsNone(forward_plan(dict(forward_entries=group,review_siblings=group,forward_count=1)))

class ReviewedUpdateTests(unittest.TestCase):
    def test_quarantined_update_cannot_replace_active_or_previous(self):
        import tempfile,runtime_manager as rm
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            old={'active':rm.BASE_ID,'previous':'a'*64}
            rm.f.atomic_json(p/'selection.json',old)
            for op in (lambda:rm.promote(p,p),lambda:rm.select(p,rm.UPDATE_ID)):
                with self.assertRaisesRegex(rm.f.Blocked,'UPDATE_MEDIA_REVIEW_FAILED'):op()
                self.assertEqual(rm.pointer(p),old)

    def test_rolling_previous_survives_failed_selection(self):
        import tempfile,runtime_manager as rm
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            a,b,c=[x*64 for x in 'abc']
            for key in (a,b,b,c):rm.select(p,key,check=lambda path,key: {})
            self.assertEqual(rm.pointer(p),dict(active=c,previous=b))
            with self.assertRaises(rm.f.Blocked):rm.select(p,a)
            self.assertEqual(rm.pointer(p),dict(active=c,previous=b))
            rm.select(p,rollback=True,check=lambda path,key: {})
            self.assertEqual(rm.pointer(p),dict(active=b,previous=c))

    def test_review_catalog_numeric_order_and_rejected_versions(self):
        import runtime_manager as rm
        from unittest.mock import patch
        def record(v,k):
            return dict(version=v,sha256='1'*64,lock_sha256=k*64,db_sha256='2'*64,media_sha256='3'*64,media_review='PASS')
        reviews=[record('1.3.0.8','a'),record('1.3.0.10','b')]
        with patch.dict(rm.f.LOCK,reviewed_updates=reviews):
            self.assertEqual(rm.next_review(rm.BASE_ID),'b'*64)
            self.assertEqual(rm.next_review('a'*64),'b'*64)
            self.assertIsNone(rm.next_review('b'*64))
            self.assertIsNone(rm.next_review('c'*64))
            reviews.append(record('1.3.0.9','d'))
            with self.assertRaises(rm.f.Blocked):rm.review_catalog()
            reviews.pop()
            reviews[0]['media_review']='PENDING'
            with self.assertRaises(rm.f.Blocked):rm.review_catalog()

class MaterialNavigationTests(unittest.TestCase):
    def test_material_context_and_scopes(self):
        ui=(Path(__file__).resolve().parents[1]/"src/ProductUI/Program.cs").read_text(encoding="utf-8")
        self.assertNotIn('Nav("open","素材库"',ui)
        self.assertIn('Nav("collect","收集工作台"',ui)
        self.assertIn('ViewRuleDetails(rule)',ui)
        self.assertIn('ShowRuleMenu(rule,0,0,more)',ui)
        self.assertIn('Link(I(rule["material_count"]).ToString(),()=>Records(rule)',ui)
        self.assertIn('Link(I(rule["pending_count"]).ToString(),()=>QualityOverview(rule)',ui)
        self.assertIn('SortBy(matTitle,2',ui)
        self.assertIn('SortBy(todoTitle,3',ui)
        self.assertIn('SortBy(groupTitle,1',ui)
        self.assertIn('SetToolTip(directory,',ui)
        self.assertNotIn('"待收集"',ui)
        self.assertNotIn('Add(head,"历史重命名"',ui)
        self.assertIn('("历史素材重命名…",()=>RenameHistory(rows.Where',ui)
        self.assertNotIn('OpenDialogPage("管理规则"',ui)
        self.assertNotIn('("versions","版本")',ui)
        self.assertNotIn('Link("版本 ',ui)
        self.assertNotIn('Item("打开保存目录"',ui)
        self.assertNotIn('Item("素材档案"',ui)
        self.assertIn('Records(rule,publicationFilter:"pending")',ui)
        self.assertIn('pending_review=S(item["archive_state"])=="pending"',ui)
        self.assertIn('WriteScope(ReadScope() with {Last=chosen.ToArray()})',ui)
        self.assertIn('enabled.Intersect(pref.Fixed)',ui)
        self.assertIn('quickIds??checkedGroups?.ToArray()',ui)
        self.assertNotIn('key=="versions"?"records"',ui)
        self.assertNotIn('Choose("选择群聊"',ui)
        self.assertIn('OpenGroup(target,rules[index])',ui)
        versions=ui.split('async Task Versions(',1)[1].split('Task OpenPage(',1)[0]
        self.assertIn('Versions(rule,scopes[index])',versions)
        self.assertNotIn('=>Records(rule)',versions)
        self.assertIn('Text="定位微信消息"',ui)
        self.assertIn('LocateMessage(r,target)',ui)
        self.assertNotIn('Add(listTools,"定位微信消息"',ui)
        for action in ("版本对比","校验并定位","重试本群待办"):
            self.assertIn(f'Add(listTools,"{action}"',ui)
            self.assertNotIn(f'Add(actions,"{action}"',ui)

    def test_version_pager_and_account_identity(self):
        src=Path(__file__).resolve().parents[1]/"src"
        ui=(src/"ProductUI/Program.cs").read_text(encoding="utf-8")
        wizard=(src/"ProductUI/GroupWizard.cs").read_text(encoding="utf-8")
        self.assertIn('versionPager=new(){Dock=DockStyle.Bottom',ui)
        for action in ("上一页","下一页","刷新"):
            self.assertIn(f'Add(versionPager,"{action}",()=>Versions',ui)
        self.assertNotIn('本机账号',wizard)
        self.assertIn('S(n["wxid"])',wizard)
        self.assertIn('command="account_profile",approved=true,account=id',wizard)
        self.assertIn('nicknames[id]=name',wizard)
        self.assertIn('!n.ContainsKey("cached_name")',wizard)
        self.assertIn('await fillProfiles()',wizard)
        self.assertIn('cache=true,automatic',wizard)

    def test_rule_editor_common_and_naming(self):
        editor=(Path(__file__).resolve().parents[1]/"src/ProductUI/RuleLayoutEditor.cs").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'Section\("([^"]+)"',editor),["收集与保存","文件命名"])
        main,naming=editor.split('Section("文件命名")')
        for item in ('Row("保存根目录",root,browse)','Pair(group,folder','Labeled("图片品质"','Row("缺失处理"'):
            self.assertIn(item,main)
        for item in ('Fold("相册主题','Fold("人物与纪念日','Template("图片文件名"','Template("视频文件名"'):
            self.assertIn(item,naming)
    def test_notice_theme_coverage(self):
        root=Path(__file__).resolve().parents[1]
        for folder in (root/'src/ProductUI', root/'tools/SourceRoute'):
            for source in folder.glob('*.cs'):
                self.assertNotIn('MessageBox.Show(',source.read_text(encoding='utf-8'),source.name)
        style=(root/'src/ProductUI/ProductStyle.cs').read_text(encoding='utf-8').split('internal static class ProductNotice',1)[1]
        self.assertNotIn('new TextBox',style)
        self.assertIn('new MessageBody',style)
        for token in ('ProductStyle.Apply(box)','ProductStyle.Button(accept,true)','MessageBoxDefaultButton.Button2','DialogResult.No'):
            self.assertIn(token,style)

    def test_checked_collection_scope_and_inline_review(self):
        ui=(Path(__file__).resolve().parents[1]/"src/ProductUI/Program.cs").read_text(encoding="utf-8")
        self.assertIn('payload["rule_ids"]',ui)
        for command in ('review_fill','collect_fill','review','collect'):
            self.assertRegex(ui,r'WithSelection\(new\s*\{command="'+command+'"')
        self.assertIn('await ConfirmCollection(prompt',ui)
        self.assertIn('ShowCollectionReview(prompt,details,proceed,groupNames)',ui)
        self.assertIn('toggle.Text=expand?"返回摘要":"查看详情"',ui)
        scope=ui.split('var reviewRules=',1)[1].split('if(ruleRetry &&',1)[0]
        self.assertNotIn('r["account"]',scope)
        self.assertNotIn('r["chat"]',scope)
        manual=ui.split('async Task ManualQueue(',1)[1]
        self.assertIn('selected==null?checkedGroups:new HashSet<string>{selected}',manual)
        self.assertIn('scopeIds.Contains(S(x["rule_id"]))',manual)
        self.assertIn('rules.Length!=scopeIds.Count',manual)
        self.assertIn('await InlineDecision',manual)
        self.assertNotIn('subpage.Controls.Add(dialog)',manual)
        self.assertIn('owners[x]',manual)
        self.assertIn('dialog.ShowDialog(this)',manual)
        self.assertNotIn('结束人工补录',manual)
        self.assertIn('e.KeyData!=Keys.Escape',manual)
        self.assertIn('if(working){e.Cancel=true;pending?.TrySetResult(false);}',manual)
        self.assertNotIn('Add(actions,"项目主页"',ui)
        self.assertIn('Text="打开项目主页"',ui)
        self.assertNotIn('Add(head,"Quicker · "',ui)
        self.assertNotIn('Row("独立运行目录"',ui)
        self.assertIn('updateId.Length>0',ui)
        self.assertIn('dialog.ShowDialog(this)!=DialogResult.OK||!allowed',ui)
        self.assertIn('new ChoiceBox',manual)
        self.assertNotIn('new ComboBox',manual)
        self.assertNotIn('Reset("manual"',manual)
        self.assertIn('CanImport(x)',manual)
        self.assertNotIn('!Confirm(',manual)
    def test_stop_remains_available_during_preflight(self):
        ui=(Path(__file__).resolve().parents[1]/"src/ProductUI/Program.cs").read_text(encoding="utf-8")
        self.assertIn("stopSlot.Controls.Add(safeStop)",ui)
        self.assertIn("safeStop.Enabled=(preparingCollection||collecting)&&!stopping",ui)
        self.assertIn("safeStop.Click+=async(_,_)=>await RequestSafeStop()",ui)
        start=ui.split("async Task ExecuteCollection(",1)[1].split("static string LocalDate",1)[0]
        self.assertLess(start.index("preparingCollection=true"),start.index("await LoadRules"))
        for check in ("await LoadRules","await CheckCommand","var review=fill?"):
            self.assertIn("if(abortPreparation)return;",start.split(check,1)[1].splitlines()[0])
        self.assertLess(start.rindex("if(abortPreparation)return;"),start.index("activeRun=Guid"))
        self.assertIn("stoppingRun=null",ui.split("async Task RequestSafeStop()",1)[1].split("void ApplyTaskControls",1)[0])
    def test_beginner_ux_and_prebuilt_route_contracts(self):
        root=Path(__file__).resolve().parents[1]
        ui=(root/"src/ProductUI/Program.cs").read_text(encoding="utf-8")
        editor=(root/"src/ProductUI/RuleLayoutEditor.cs").read_text(encoding="utf-8")
        setup=(root/"tools/SourceRoute/Setup.cs").read_text(encoding="utf-8")
        install=(root/"tools/SourceRoute/Install.cs").read_text(encoding="utf-8")
        native=(root/"tools/SourceRoute/Native.cs").read_text(encoding="utf-8")
        self.assertNotIn("正式收集门禁关闭",ui)
        self.assertNotIn(',"WMF")',ui)
        self.assertNotIn(',"WMF")',editor)
        for token in ("WeChatCompatibility(","DetectWeChatVersion(","ShowSilentSummaryToast(","CheckAppUpdate(","静默收集完成后显示结果气泡"):
            self.assertIn(token,ui)
        self.assertIn('Fold("更多收集、品质与分类设置',editor)
        self.assertIn("查看技术与安全说明",setup)
        self.assertIn("InstallPrebuilt(",install)
        self.assertIn("PrebuiltZip",native)

    def test_v2014_window_focus_anti_flicker_and_silent_subprocesses(self):
        root=Path(__file__).resolve().parents[1]
        ui=(root/"src/ProductUI/Program.cs").read_text(encoding="utf-8")
        self.assertIn("SilentCollectPreferred()",ui)
        self.assertIn("左键收集时最小化后台运行",ui)
        self.assertIn('"OPERATION_BLOCKED"=>',ui)
        self.assertIn("FriendlyError(",ui)
        self.assertIn("startButtonPrimary!=primary",ui)
        render=ui.split("void RenderTaskProgress(",1)[1].split("static string[] ProgressCells(",1)[0]
        self.assertNotIn('label.Text=$"{cells[0]}',render)
        self.assertNotIn("summary.Text=ObservedDone",render)
        for rel in ("src/product_service.py","src/closure_cli.py","src/product_bridge.py","src/r4d_archive.py","src/foundation.py","src/runtime_manager.py","src/product_dependencies.py"):
            self.assertIn("CREATE_NO_WINDOW",(root/rel).read_text(encoding="utf-8"),rel)

    def test_merged_forward_local_media_ui_labels_and_selection(self):
        root=Path(__file__).resolve().parents[1]
        ui=(root/"src/ProductUI/Program.cs").read_text(encoding="utf-8")
        editor=(root/"src/ProductUI/RuleLayoutEditor.cs").read_text(encoding="utf-8")
        wizard=(root/"src/ProductUI/GroupWizard.cs").read_text(encoding="utf-8")
        for token in (
            '"image_forward_record_verified"=>',
            '"video_forward_record_verified"=>',
            '"file_forward_record_verified"=>',
            '"MERGED_MEDIA_NOT_DOWNLOADED"=>',
            'is ("archived" or "linked")',
            'B(entry?["local_record"])',
            '收录范围与自动排除',
        ):
            self.assertIn(token,ui)
        self.assertIn('纯文字、语音、表情、链接、小程序、视频号卡片、群接龙、纯文本公告',editor)
        self.assertIn('Row("自动排除"',wizard)
