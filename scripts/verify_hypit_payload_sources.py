"""验证本轮维护源码逐字节进入实际载荷；只检查明确维护目录，不扫描vendor。"""
import argparse
import hashlib
import json
from pathlib import Path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    p=argparse.ArgumentParser();p.add_argument('--target',required=True);p.add_argument('--output',required=True)
    args=p.parse_args();root=Path(__file__).resolve().parents[1];target=Path(args.target)
    assert target.is_dir()
    pairs=[]
    for src in (root/'legacy/app/src').glob('*.py'):
        if src.name=='legacy_bootstrap.py': src=root/'legacy_compat/legacy_bootstrap.py'
        pairs.append((src,Path('resources/backend/legacy/app/src')/src.name))
    pairs.append((root/'legacy/config.ini',Path('resources/backend/legacy/config.ini')))
    for name in ('koubo','ranking','street'):
        for file in ('template.json','main.svml','main.svrun','recipes.svs'):
            rel=Path('hypit-templates')/name/file
            pairs.append((root/'legacy'/rel,Path('resources/backend/legacy')/rel))
    for rel in ('index.html','build-info.json'):
        pairs.append((root/'frontend/dist'/rel,Path('resources/backend/_internal/frontend/dist')/rel))
    rows=[]
    for src,rel in pairs:
        dst=target/rel
        expected=sha(src);actual=sha(dst) if dst.is_file() else None
        rows.append({'source':str(src.relative_to(root)),'target':rel.as_posix(),'sha256':actual,'pass':expected==actual})
    result={'target':str(target),'pass':all(r['pass'] for r in rows),'files':rows,'count':len(rows)}
    Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'pass':result['pass'],'count':len(rows),'failures':[r for r in rows if not r['pass']]},ensure_ascii=False))
    return 0 if result['pass'] else 1


if __name__=='__main__': raise SystemExit(main())
