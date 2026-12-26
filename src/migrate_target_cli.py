"""Optional migration of a saved destination, then explicitly approved copying."""
import sys
from pathlib import Path
import foundation as f
import runtime_manager as rm
from rule_store import RuleStore
from live_validation import pick
from full_media_cli import safe_root
from destination_migration import change_destination
from target_publish import publish
from collection_core import CoreError

def main():
    try:
        rm.require_windows();root,pilot=safe_root(Path(f.DEFAULT_ROOT))
        with rm.mutex(root):
            rules=[r for r in RuleStore(root).list() if r.enabled and not r.deleted]
            if not rules:raise CoreError('NO_ENABLED_RULES')
            rule=pick(rules,lambda r:r.display_name,'选择要变更保存目录的规则：')
            print('当前目录：',rule.destination)
            path=input('输入新的已存在目录（回车保留当前目录，用于恢复未完成绑定）：').strip().strip('"') or rule.destination
            print('目标：',path,'\n不会删除旧目录或旧素材；只变更目标目录并复制已验证归档。')
            if input('确认变更并复制，输入 MIGRATE：').strip()!='MIGRATE':return 2
            new,state=change_destination(root,pilot,rule,path,approved=True)
            print(state)
            result=publish(root,pilot,new,approved=True)
            print(result)
            return 0 if result['status'] in ('PUBLISHED_OBSERVED_ARCHIVES','NO_ELIGIBLE_FILES','ALREADY_PILOT_DESTINATION') else 3
    except (f.Blocked,CoreError,OSError) as e:print('未完成：',str(e) if isinstance(e,(f.Blocked,CoreError)) else type(e).__name__);return 3
    except KeyboardInterrupt:return 2
if __name__=='__main__':sys.exit(main())
