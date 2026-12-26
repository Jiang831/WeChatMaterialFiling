"""S3 closure acceptance: publish previously collected files without opening WeChat."""
import argparse,sys,uuid
from pathlib import Path
from datetime import datetime,timezone
import foundation as f
import runtime_manager as rm
from full_media_cli import safe_root
from rule_store import RuleStore
from target_publish import publish
from collection_core import CoreError

FILENAME='WMF_S3_Closure_Publish_Report.json'
def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));a=p.parse_args()
    report={'anchor':f.ANCHOR,'version':f.VERSION,'batch':'S3_CLOSURE_TARGET_PUBLICATION','run_id':uuid.uuid4().hex,'started_utc':datetime.now(timezone.utc).isoformat(),'production_gate':'BLOCKED','cursor_committed':False,'rules':[]}
    try:
        rm.require_windows();root,pilot=safe_root(a.root)
        with rm.mutex(root):
            rules=[r for r in RuleStore(root).list() if r.enabled and not r.deleted]
            if not rules:raise CoreError('NO_ENABLED_RULES')
            print('仅复制已验证归档文件，不读取微信、不删除源文件、不覆盖目标文件。')
            for i,r in enumerate(rules,1):
                print(f'规则 {i}/{len(rules)}：{r.display_name}\n目标：{r.destination}')
                if input('确认向上述目录写入真实素材？输入 COPY，回车跳过：').strip()!='COPY':
                    report['rules'].append({'status':'SKIPPED'});continue
                try:
                    if r not in RuleStore(root).list():raise CoreError('RULE_REVISION_CONFLICT')
                    result=publish(root,pilot,r,approved=True,progress=lambda i,n,c:print(f'{i}/{n} {c}',flush=True) if i%20==0 or i==n else None)
                except (CoreError,OSError) as e:result={'status':'BLOCKED','reason':str(e) if isinstance(e,CoreError) else type(e).__name__}
                report['rules'].append(result)
        report['status']='PUBLICATION_ATTEMPTED'
    except (CoreError,f.Blocked) as e: report.update(status='BLOCKED',reason=str(e))
    except (Exception,KeyboardInterrupt) as e:report.update(status='ERROR',error_type=type(e).__name__)
    report['finished_utc']=datetime.now(timezone.utc).isoformat()
    try:f.atomic_json(safe_root(a.root)[0]/'logs'/FILENAME,report)
    except Exception:print('无法写入报告。');return 1
    print('报告：',FILENAME)
    return 0 if report['status']=='PUBLICATION_ATTEMPTED' and all(x['status'] in ('PUBLISHED_OBSERVED_ARCHIVES','ALREADY_PILOT_DESTINATION','NO_ELIGIBLE_FILES','SKIPPED') for x in report['rules']) else 3
if __name__=='__main__':sys.exit(main())
