"""在独立任务库中准备中断任务，提供真实 Agent 重试与服务重建验收。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAB = Path(os.environ["JIURI_VERIFY_LAB"]).resolve()
SOURCE = Path(os.environ.get("JIURI_VERIFY_PREVIOUS") or
              ROOT / "docs/evidence/optimization-20261110/package16-startup-recovery").resolve()
SOURCE_DATA = SOURCE / "data"
SOURCE_DB = SOURCE_DATA / "tasks.db"
assert SOURCE_DB.is_file() and not LAB.exists(), "Use a new evidence directory"
assert not LAB.is_relative_to(SOURCE) and not SOURCE.is_relative_to(LAB)
assert not any(SOURCE_DB.with_name(SOURCE_DB.name + suffix).exists() for suffix in ("-wal", "-shm")), \
    "Close the source application before copying its database"
LAB.mkdir(parents=True)
(LAB / "data").mkdir()


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def digest(value):
    return hashlib.sha256(dump(value).encode("utf-8")).hexdigest()


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(name, value):
    (LAB / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


original_hash = file_hash(SOURCE_DB)
shutil.copy2(SOURCE_DB, LAB / "data/tasks.db")
config = json.loads((SOURCE_DATA / "config.json").read_text(encoding="utf-8"))
original_output = config.get("output_dir")
config.update(output_dir=str(LAB / "outputs"), llm={})
(LAB / "data/config.json").write_text(dump(config), encoding="utf-8")
conn = sqlite3.connect(LAB / "data/tasks.db")
conn.row_factory = sqlite3.Row
sid = conn.execute("SELECT session_id FROM agent_session_selection WHERE workspace='agent'").fetchone()[0]
session_before = dict(conn.execute("SELECT * FROM agent_sessions WHERE session_id=?", (sid,)).fetchone())
plan = json.loads(conn.execute("SELECT plan FROM agent_session_plans WHERE session_id=? AND plan_revision=?",
                              (sid, session_before["plan_revision"])).fetchone()[0])
assert plan["revision"] == 3 and plan["generated_by"] == "manual"
parents = [dict(row) for row in conn.execute(
    "SELECT * FROM tasks WHERE client_request_id LIKE ? ORDER BY task_id", ("agsess:" + sid + ":%",))]
assert len(parents) == 2 and all(row["state"] == "succeeded" for row in parents)
assert {"preview" if ":preview:" in row["client_request_id"] else "render" for row in parents} == {"preview", "render"}
events = [dict(row) for row in conn.execute(
    "SELECT seq,payload FROM agent_session_events WHERE session_id=? AND event_type='execution_result'", (sid,))]
assert len(events) == 2
messages = []
for event in events:
    payload = json.loads(event["payload"])
    assert payload["task_id"] in {row["task_id"] for row in parents}
    matching = [dict(row) for row in conn.execute(
        "SELECT message_id,text FROM agent_session_messages WHERE session_id=? AND role='assistant' AND text=?",
        (sid, payload["text"]))]
    assert len(matching) == 1
    messages.extend(matching)
confirmation_changes = []
intent_changes = []
with conn:
    for event in events:
        assert conn.execute("DELETE FROM agent_session_events WHERE session_id=? AND seq=? AND event_type='execution_result'",
                            (sid, event["seq"])).rowcount == 1
    for message in messages:
        assert conn.execute("DELETE FROM agent_session_messages WHERE session_id=? AND message_id=?",
                            (sid, message["message_id"])).rowcount == 1
    conn.execute("UPDATE agent_sessions SET output_dir=? WHERE session_id=?", (str(LAB / "outputs"), sid))
    for parent in parents:
        request = json.loads(parent["request"])
        request["output_dir"] = str(LAB / "outputs")
        state = "queued" if ":preview:" in parent["client_request_id"] else "running"
        conn.execute("UPDATE tasks SET request=?,output_dir=?,state=?,stage=?,result=NULL,error=NULL,finished_at=NULL,message=? WHERE task_id=?",
                     (dump(request), str(LAB / "outputs"), state, state,
                      "Controlled verification: unfinished before service reconstruction", parent["task_id"]))
        intent = conn.execute("SELECT * FROM agent_submission_intents WHERE session_id=? AND task_id=?",
                              (sid, parent["task_id"])).fetchone()
        assert intent
        intent_changes.append(dict(intent))
        conn.execute("UPDATE agent_submission_intents SET request_digest=? WHERE session_id=? AND client_request_id=?",
                     (digest(request), sid, parent["client_request_id"]))
        if intent["confirmation_id"]:
            row = dict(conn.execute("SELECT * FROM agent_session_confirmations WHERE session_id=? AND confirmation_id=?",
                                    (sid, intent["confirmation_id"])).fetchone())
            confirmation_changes.append(row)
            args = json.loads(row["args"])
            args["output_dir"] = str(LAB / "outputs")
            snapshot = json.loads(row["snapshot"])
            snapshot.update(output_dir=str(LAB / "outputs"), request_digest=digest(request))
            confirmation_digest = digest({"session_id": sid, "action": row["action"], "args": args,
                "plan_revision": int(session_before["plan_revision"]),
                "asset_manifest_revision": int(session_before["asset_manifest_revision"]),
                "output_dir": str(LAB / "outputs"), "expires_at": row["expires_at"]})
            conn.execute("UPDATE agent_session_confirmations SET args=?,digest=?,request_body=?,request_digest=?,snapshot=? WHERE session_id=? AND confirmation_id=?",
                         (dump(args), confirmation_digest, dump(request), digest(request), dump(snapshot), sid, row["confirmation_id"]))
prepared_parents = [dict(conn.execute("SELECT * FROM tasks WHERE task_id=?", (row["task_id"],)).fetchone()) for row in parents]
prepared = {"sourceDatabase": str(SOURCE_DB), "sourceSha256": original_hash,
    "copyDatabase": str(LAB / "data/tasks.db"), "sessionId": sid, "plan": plan,
    "originalParents": parents, "preparedParents": prepared_parents,
    "sessionBefore": session_before, "sessionOutputDir": str(LAB / "outputs"),
    "settingOutputDirBefore": original_output, "settingOutputDirAfter": config["output_dir"],
    "removedEvents": events, "removedMessages": messages,
    "originalConfirmations": confirmation_changes, "originalIntents": intent_changes,
    "totalTasks": conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
    "modelConfigurationClearedInCopy": True}
conn.close()
write("prepared.json", prepared)
assert file_hash(SOURCE_DB) == original_hash
if os.environ.get("JIURI_VERIFY_PREPARE_ONLY") == "1":
    write("server.json", {"agentRetry": True, "prepareOnly": True, "sessionId": sid,
        "interrupted": [row["task_id"] for row in parents], "sourceSha256": original_hash,
        "sourceDatabase": str(SOURCE_DB), "dataDir": str(LAB / "data")})
    print(json.dumps({"ok": True, "prepared": True, "tasks": len(parents), "paidCalls": 0}), flush=True)
    sys.exit(0)
os.environ.update(JIURI_DATA_DIR=str(LAB / "data"), JIURI_NO_LEGACY="1", JIURI_UPDATE_DISABLE="1")
sys.path.insert(0, str(ROOT / "backend"))
network_blocks = []
model_calls = []


def local_network(event, args):
    if event in ("socket.connect", "socket.sendto"):
        host = args[1][0]
        if host not in ("127.0.0.1", "localhost", "::1"):
            network_blocks.append({"event": event, "host": str(host)})
            write("network-blocks.json", network_blocks)
            raise OSError("Verification permits only local network requests")


sys.addaudithook(local_network)
from jiuri.server import JiuriService


class NoModelGateway:
    def agent_status(self):
        return {"ready": False, "configured": False}

    def request(self, *args, **kwargs):
        model_calls.append({"path": str(args[0]) if args else ""})
        write("model-calls.json", model_calls)
        raise AssertionError("Agent retry verification must not call a model")


def create_service(port=0):
    service = JiuriService(data_dir=str(LAB / "data"), token="agent-retry-local-only")
    service.ctx.agent_sessions._intent_gateway = lambda: NoModelGateway()
    service.start(port=port)
    return service


def task_rows(service):
    return [dict(row) for row in service.db.query("SELECT task_id,client_request_id,state,stage,request,result,error FROM tasks ORDER BY task_id")]


service = None
port = 0
restarts = []
try:
    service = create_service()
    port = service.port
    assert set(service.interrupted) == {row["task_id"] for row in parents}
    write("server.json", {"agentRetry": True, "base": service.base_url, "sessionId": sid,
        "browser": str(ROOT / "legacy/vendor/hypit/browser/chrome-headless-shell-win64/chrome-headless-shell.exe"),
        "pid": os.getpid(), "port": port, "interrupted": service.interrupted, "tasks": task_rows(service)})
    print(json.dumps({"base": service.base_url, "interrupted": len(service.interrupted), "pid": os.getpid()}), flush=True)
    while not (LAB / "stop").exists():
        restart = LAB / "restart-request.json"
        if restart.exists():
            generation = int(json.loads(restart.read_text(encoding="utf-8"))["generation"])
            assert generation == len(restarts) + 1 and generation <= 2
            before = task_rows(service)
            service.stop()
            service = create_service(port)
            after = task_rows(service)
            assert before == after and not service.interrupted
            state = {"generation": generation, "port": port, "tasksBefore": before, "tasksAfter": after,
                     "paidCalls": 0, "modelCalls": len(model_calls)}
            restarts.append(state)
            restart.unlink()
            write("restart-complete.json", state)
        time.sleep(0.2)
finally:
    if service:
        service.stop()
    check = socket.socket()
    released = check.connect_ex(("127.0.0.1", port)) != 0 if port else True
    check.close()
    summary = {"sourceSha256Before": original_hash, "sourceSha256After": file_hash(SOURCE_DB),
        "sourcePreserved": file_hash(SOURCE_DB) == original_hash, "pid": os.getpid(), "port": port,
        "portReleased": released, "modelCalls": model_calls, "networkBlocks": network_blocks,
        "paidCalls": 0, "restarts": restarts}
    write("server-complete.json", summary)
    assert summary["sourcePreserved"] and released and not model_calls and not network_blocks
