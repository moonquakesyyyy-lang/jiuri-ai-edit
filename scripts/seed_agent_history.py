"""Seed a fresh verification session beyond message and event page limits."""
import json
import sqlite3
import sys
from pathlib import Path

lab = Path(sys.argv[1]).resolve()
assert lab.parent == Path(__file__).resolve().parents[1] / "docs/evidence/agent-audio-20261111"
database = lab / "data/tasks.db"
session_id = sys.argv[2]
with sqlite3.connect(database, timeout=10) as connection:
    assert connection.execute("SELECT 1 FROM agent_sessions WHERE session_id=?", (session_id,)).fetchone()
    seq = connection.execute("SELECT COALESCE(MAX(seq),0) FROM agent_session_events WHERE session_id=?", (session_id,)).fetchone()[0]
    for index in range(520):
        connection.execute(
            "INSERT INTO agent_session_messages(session_id,message_id,role,text,run_id,ts) VALUES(?,?,?,?,?,?)",
            (session_id, "history_%04d" % index, "assistant", "历史消息%04d" % index,
             "history", "2026-11-10T00:00:00+08:00"))
        connection.execute(
            "INSERT INTO agent_session_events(session_id,seq,run_id,event_type,payload,ts) VALUES(?,?,?,?,?,?)",
            (session_id, seq + index + 1, "history", "tool_result",
             json.dumps({"tool": "validate_plan", "ok": True, "result": {"ok": True}}),
             "2026-11-10T00:00:00+08:00"))
print(json.dumps({"messages": 520, "events": 520}))
