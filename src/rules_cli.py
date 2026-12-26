import argparse,json,sys
from pathlib import Path
import foundation as f
from rule_store import RuleStore,CoreError

def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));s=p.add_subparsers(dest='command',required=True)
    s.add_parser('list'); c=s.add_parser('create');c.add_argument('json_file',type=Path)
    e=s.add_parser('edit');e.add_argument('id');e.add_argument('revision',type=int);e.add_argument('json_file',type=Path)
    d=s.add_parser('delete');d.add_argument('id');d.add_argument('revision',type=int)
    a=p.parse_args()
    try:
        r=RuleStore(a.root)
        if a.command=='list': data=[x.as_dict() for x in r.list()]
        elif a.command=='create':data=r.create(f.load(a.json_file)).as_dict()
        elif a.command=='edit':data=r.edit(a.id,a.revision,f.load(a.json_file)).as_dict()
        else:data=r.delete(a.id,a.revision).as_dict()
        print(json.dumps({'status':'OK','data':data,'production_enabled':False},ensure_ascii=True));return 0
    except (CoreError,f.Blocked) as e: print(json.dumps({'status':'BLOCKED','reason':str(e)}));return 2
    except Exception as e: print(json.dumps({'status':'ERROR','error_type':type(e).__name__}));return 1
if __name__=='__main__':sys.exit(main())
