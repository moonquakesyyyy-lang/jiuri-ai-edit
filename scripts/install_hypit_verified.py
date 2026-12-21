"""自用安装事务：甲安装后97项源码SHA一致；乙用户数据安装前后SHA/mtime不变；
丙旧安装由官方解包事务保留完整rollback树；庚安装后单独运行真实六步尺（另行执行）。
不启动升级后的用户会话，不修改凭据；发现进行中任务时拒绝关闭应用和安装。
"""
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import subprocess
import time

ROOT=Path(__file__).resolve().parents[1]
DATA=Path(os.environ['LOCALAPPDATA'])/'JiuriAIEdit'
INSTALL=Path('D:/J2')
SETUP=Path('D:/hypit-lab/r20-native-final/install/九日AI剪辑_Setup_2.2.5_electron.exe')
REPORT=Path('D:/hypit-lab/r20-native-final/install-transaction.json')


def sha(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def fingerprint():
    # 真实AppData整棵数据树；安装器不得写入，日志/profile也不能变。
    rows={}
    for p in DATA.rglob('*'):
        if p.is_file():
            stat=p.stat();rows[str(p.relative_to(DATA))]=[stat.st_size,stat.st_mtime_ns,sha(p)]
    assert rows
    return rows


def main():
    assert INSTALL.is_dir() and DATA.is_dir() and SETUP.is_file()
    con=sqlite3.connect(f'file:{(DATA/"tasks.db").as_posix()}?mode=ro',uri=True)
    active=con.execute("select count(*) from tasks where state in ('queued','running','cancelling')").fetchone()[0]
    con.close()
    assert active==0,'有正在执行任务，保留应用状态，暂不安装'
    # 正常窗口关闭，让原有会话安全退出与SQLite落盘；不强杀后台任务。
    command="$p=Get-Process -Name 'jiuri-shell' -ErrorAction SilentlyContinue | Where-Object {$_.Path -eq 'D:\\J2\\jiuri-shell.exe'}; $p | ForEach-Object {if($_.MainWindowHandle -ne 0){[void]$_.CloseMainWindow()}}"
    subprocess.run(['pwsh','-NoLogo','-NoProfile','-NonInteractive','-Command',command],check=True)
    time.sleep(6)
    # 安装器仍会完成Restart Manager占用检查；安装前关闭完成后才采用户数据指纹。
    before=fingerprint()
    old_backend=sha(INSTALL/'resources/backend/jiuri-backend.exe')
    start=time.time()
    proc=subprocess.run([str(SETUP),'/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/CLOSEAPPLICATIONS','/DIR=D:\\J2',
                         '/LOG=D:\\hypit-lab\\r20-native-final\\inno-install.log'],timeout=1200)
    after=fingerprint()
    unchanged=before==after
    differences=sorted(k for k in before.keys()|after.keys() if before.get(k)!=after.get(k))
    tx=json.loads((INSTALL/'.installer/transaction.json').read_text(encoding='utf-8'))
    rollback=Path(tx['backup'])
    assert rollback.is_dir()
    rollback_match=sha(rollback/'resources/backend/jiuri-backend.exe')==old_backend
    report={'installer':str(SETUP),'installer_sha256':sha(SETUP),'target':str(INSTALL),'exit_code':proc.returncode,
            'seconds':round(time.time()-start,2),'protected_data':str(DATA),'protected_file_count':len(before),
            'protected_data_unchanged':unchanged,'changed_files':differences,'rollback':str(rollback),
            'rollback_backend_matches_old':rollback_match}
    REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
    assert proc.returncode==0 and unchanged and rollback_match
    subprocess.run(['python','-X','utf8',str(ROOT/'scripts/verify_hypit_payload_sources.py'),'--target',str(INSTALL),
                    '--output','D:/hypit-lab/r20-native-final/installed-source-alignment.json'],check=True)


if __name__=='__main__':main()
