"""固定判据：甲安装器与新旧片SHA一致；乙源验收清单逐字节/mtime未变；
丙新旧片与说明并排；庚官方安装事务保护用户数据且安装后源码SHA一致。
复用技能原始骨架，不删除既有目录；本脚本只新建selfuse-delivery-r20证据目录。
"""
import importlib.util
from pathlib import Path
import sys

SKELETON=Path.home()/'.qoder/skills/delivery-tree-sync-with-hashes/scripts/delivery_sync_skeleton.py'
spec=importlib.util.spec_from_file_location('delivery_skeleton',SKELETON)
sync=importlib.util.module_from_spec(spec);spec.loader.exec_module(sync)
ROOT=Path(__file__).resolve().parents[1]
sync.SRC_ROOT='D:/hypit-lab'
sync.DST_ROOT='D:/hypit-lab/r20-native-final'
sync.VERSION_DIR='selfuse-delivery-r20'
sync.FILES=[('r20-native-final/install/九日AI剪辑_Setup_2.2.5_electron.exe','九日AI剪辑_Setup_2.2.5_electron.exe'),
            ('r20-clean-wizard-out/file-0003.mp4','new.mp4'),('p3/out/file-0001.mp4','old.mp4')]
sync.DIRS=[];sync.DIR_IGNORE=[];sync.EXTRA_COPIES=[]
sync.SIDE_BY_SIDE=['new.mp4','old.mp4','制作说明.txt']
sync.NOTE='r20-native-final/delivery-note.txt'
sync.PROTECTED_DIRS=[]
sync.PROTECTED_FILES=['source-alignment.json','release-alignment.json','payload-audit.json']
sync.PROTECTED_SHA256=True
sync.RULERS=[{'argv':[sys.executable,'-X','utf8',str(ROOT/'scripts/install_hypit_verified.py')],'cwd':str(ROOT)}]
if __name__=='__main__':raise SystemExit(sync.main())
