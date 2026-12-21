from __future__ import annotations

import copy
import json
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jiuri.agent_session_api import create_agent_session_router
from jiuri.agent_session_service import AgentSessionService, SessionError
from jiuri.assets import AssetStore
from jiuri.creation_canvas_api import create_creation_canvas_router
from jiuri.creation_canvas_store import CreationCanvasStore
from jiuri.db import DB_SCHEMA_VERSION, Database
from jiuri.project_space_api import create_project_space_router


def fixture_document(session_id: str, canvas_id: str = "canvas-book-01") -> dict:
    return {
        "schema_version": 1,
        "canvas_id": canvas_id,
        "project_id": session_id,
        "session_id": session_id,
        "revision": 0,
        "owner_scope": "single-user-local",
        "nodes": [
            {"id": "asset-cover", "type": "asset", "position": {"x": 50, "y": 60},
             "data": {"title": "封面", "description": "封面素材", "revision": 1, "status": "ready", "refs": ["asset-cover"]}},
            {"id": "storyboard-03", "type": "storyboard", "position": {"x": 340, "y": 60},
             "data": {"title": "分镜", "description": "图书分镜", "revision": 1, "status": "ready", "refs": ["asset-cover"]}},
        ],
        "edges": [{"id": "edge-asset-story", "source": "asset-cover", "target": "storyboard-03", "type": "smoothstep"}],
    }


@pytest.fixture
def canvas_service(tmp_path):
    db = Database(tmp_path / "canvas.db")
    ctx = SimpleNamespace(db=db, settings=SimpleNamespace(), assets=AssetStore(db, SimpleNamespace()))
    sessions = AgentSessionService(ctx)
    ctx.agent_sessions = sessions
    from jiuri.config import Settings
    from jiuri.tasks.manager import TaskManager

    settings = Settings(tmp_path / "settings.json")
    manager = TaskManager(db, settings, ctx.assets)
    from jiuri.api import AppContext, create_app
    appctx = AppContext(settings, db, ctx.assets, manager, "canvas-token")
    app = create_app(appctx)
    try:
        with TestClient(app) as client:
            client.headers["Authorization"] = "Bearer canvas-token"
            yield SimpleNamespace(client=client, ctx=appctx, sessions=sessions, db=db, app=app)
    finally:
        manager.shutdown()
        db.close()


def create_project(client, workspace: str = "agent") -> str:
    response = client.post("/api/v1/agent/sessions", json={"workspace": workspace})
    assert response.status_code == 200, response.text
    return response.json()["session"]["session_id"]


def test_v24_migration_preserves_existing_rows_and_reopening_is_idempotent(canvas_service):
    service = canvas_service
    session_id = create_project(service.client)
    service.db.execute("INSERT INTO tasks(task_id,type,state,request,created_at) VALUES(?,?,?,?,?)",
                       ("existing-task", "mix", "succeeded", "{}", "task-stamp"))
    before = {table: service.db.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"]
              for table in ("agent_sessions", "project_space_index", "tasks", "events")}
    tables = {row["name"] for row in service.db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"creation_canvases", "creation_canvas_revisions"} <= tables
    assert service.db.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")["value"] == str(DB_SCHEMA_VERSION)
    row = service.db.query_one("SELECT session_id FROM creation_canvases")
    assert row is None
    assert service.db.query_one("SELECT workspace FROM agent_sessions WHERE session_id=?", (session_id,))["workspace"] == "agent"
    service.db.close()
    reopened = Database(service.db.path)
    try:
        assert {table: reopened.query_one(f"SELECT COUNT(*) AS n FROM {table}")["n"] for table in before} == before
        assert reopened.query_one("SELECT value FROM schema_meta WHERE key='schema_version'")["value"] == str(DB_SCHEMA_VERSION)
        assert reopened.query_one("SELECT COUNT(*) AS n FROM creation_canvas_revisions")["n"] == 0
    finally:
        reopened.close()


def test_canvas_api_create_read_history_cas_conflict_and_delete(canvas_service):
    client = canvas_service.client
    session_id = create_project(client)
    prefix = f"/api/v1/projects/{session_id}/canvases"
    document = fixture_document(session_id)
    payload = {"project_id": session_id, "owner_scope": "single-user-local", "expected_revision": 0, "document": document}
    created = client.put(prefix + "/canvas-book-01", json=payload)
    assert created.status_code == 200, created.text
    saved = created.json()
    assert saved["revision"] == 1
    assert canvas_service.db.query_one(
        "PRAGMA integrity_check")[0] == "ok"
    assert canvas_service.db.query("PRAGMA foreign_key_check") == []
    assert client.get(prefix + "/canvas-book-01", params={"project_id": session_id}).json() == saved
    edited = copy.deepcopy(saved)
    edited["revision"] = 1
    edited["nodes"][1]["data"]["title"] = "修订 2"
    second = client.put(prefix + "/canvas-book-01", json={**payload, "expected_revision": 1, "document": edited})
    assert second.status_code == 200 and second.json()["revision"] == 2
    stale = client.put(prefix + "/canvas-book-01", json={**payload, "expected_revision": 1, "document": edited})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "E_CANVAS_REVISION_CONFLICT"
    assert client.get(prefix + "/canvas-book-01", params={"project_id": session_id}).json()["revision"] == 2
    assert client.get(prefix + "/canvas-book-01/revisions/1", params={"project_id": session_id}).status_code == 200
    assert client.get(prefix + "/canvas-book-01/revisions/2", params={"project_id": session_id}).status_code == 200
    historical = client.get(prefix + "/canvas-book-01/revisions/1", params={"project_id": session_id})
    assert historical.status_code == 200
    assert historical.json()["revision"] == 1
    assert historical.json()["nodes"][1]["data"]["title"] == "分镜"
    revisions = canvas_service.db.query("SELECT revision FROM creation_canvas_revisions WHERE canvas_id=? ORDER BY revision",
                                       ("canvas-book-01",))
    assert [row["revision"] for row in revisions] == [1, 2]
    assert client.get(prefix, params={"project_id": session_id}).json()["canvases"] == [second.json()]
    wrong_version_delete = client.request("DELETE", prefix + "/canvas-book-01",
                                          json={"project_id": session_id, "expected_revision": 1})
    assert wrong_version_delete.status_code == 409
    archived = client.request("DELETE", prefix + "/canvas-book-01",
                              json={"project_id": session_id, "expected_revision": 2})
    assert archived.json() == {"deleted": True}
    assert client.get(prefix + "/canvas-book-01", params={"project_id": session_id}).status_code == 404
    archived_revision = client.get(prefix + "/canvas-book-01/revisions/1", params={"project_id": session_id})
    assert archived_revision.status_code == 404
    restored = client.put(prefix + "/canvas-book-01/restore",
                          json={"project_id": session_id, "expected_revision": 2})
    assert restored.status_code == 200 and restored.json()["revision"] == 2
    assert [item["revision"] for item in client.get(prefix, params={"project_id": session_id}).json()["canvases"]] == [2]


def test_canvas_documents_and_history_survive_database_reopen(canvas_service, tmp_path):
    service = canvas_service
    session_id = create_project(service.client)
    path = f"/api/v1/projects/{session_id}/canvases/canvas-book-01"
    first = service.client.put(path, json={
        "project_id": session_id, "owner_scope": "single-user-local", "expected_revision": 0,
        "document": fixture_document(session_id),
    })
    assert first.status_code == 200
    second_document = copy.deepcopy(first.json())
    second_document["revision"] = 1
    second_document["nodes"][0]["data"]["title"] = "重启后应读取的修订"
    second = service.client.put(path, json={
        "project_id": session_id, "owner_scope": "single-user-local", "expected_revision": 1,
        "document": second_document,
    })
    assert second.status_code == 200

    backup_path = tmp_path / "canvas-restart.sqlite"
    destination = sqlite3.connect(backup_path)
    try:
        service.db._conn.backup(destination)
    finally:
        destination.close()

    reopened = Database(backup_path)
    assets = AssetStore(reopened, SimpleNamespace())
    from jiuri.config import Settings
    from jiuri.tasks.manager import TaskManager
    from jiuri.api import AppContext, create_app

    manager = TaskManager(reopened, Settings(tmp_path / "restart-settings.json"), assets)
    app_context = AppContext(service.ctx.settings, reopened, assets, manager, "canvas-token")
    app = create_app(app_context)
    try:
        with TestClient(app) as client:
            client.headers["Authorization"] = "Bearer canvas-token"
            restored = client.get(path, params={"project_id": session_id})
            historical = client.get(path + "/revisions/1", params={"project_id": session_id})
            assert restored.status_code == 200 and restored.json() == second.json()
            assert historical.status_code == 200 and historical.json() == first.json()
        assert reopened.query_one("PRAGMA integrity_check")[0] == "ok"
        assert reopened.query("PRAGMA foreign_key_check") == []
    finally:
        manager.shutdown()
        reopened.close()


def test_simultaneous_revision_zero_writes_admit_one_winner(canvas_service):
    service = canvas_service
    session_id = create_project(service.client)

    def save(title: str):
        draft = fixture_document(session_id)
        draft["nodes"][1]["data"]["title"] = title
        client = TestClient(service.app)
        client.headers["Authorization"] = "Bearer canvas-token"
        try:
            response = client.put(f"/api/v1/projects/{session_id}/canvases/canvas-book-01", json={
                "project_id": session_id, "owner_scope": "single-user-local", "expected_revision": 0, "document": draft})
            return response.status_code, response.json()
        except Exception as exc:
            return 599, {"error": str(exc)}
        finally:
            client.close()

    with ThreadPoolExecutor(max_workers=8) as workers:
        outcomes = list(workers.map(save, [f"并发修订 {index}" for index in range(8)]))
    assert sum(status == 200 for status, _result in outcomes) == 1
    conflicts = [result for status, result in outcomes if status == 409]
    assert len(conflicts) == 7
    assert all(result["detail"]["code"] == "E_CANVAS_REVISION_CONFLICT" for result in conflicts)
    head = service.client.get(f"/api/v1/projects/{session_id}/canvases/canvas-book-01",
                              params={"project_id": session_id}).json()
    assert head["revision"] == 1
    assert service.db.query_one("SELECT COUNT(*) AS n FROM creation_canvas_revisions")["n"] == 1


@pytest.mark.parametrize("mutate,code", [
    (lambda doc: doc.update(schema_version=2), "E_CANVAS_SCHEMA"),
    (lambda doc: doc["nodes"].append(copy.deepcopy(doc["nodes"][0])), "E_CANVAS_NODE_ID"),
    (lambda doc: doc["nodes"][0].update(id="synthetic-0"), "E_CANVAS_SYNTHETIC"),
    (lambda doc: doc["edges"][0].update(id="synthetic-edge-0-1"), "E_CANVAS_EDGE_ID"),
    (lambda doc: doc["edges"][0].update(target="missing"), "E_CANVAS_EDGE"),
    (lambda doc: doc["edges"].append({"id": "edge-story-asset", "source": "storyboard-03", "target": "asset-cover"}),
     "E_CANVAS_CYCLE"),
    (lambda doc: doc.update(owner_scope="other"), "E_CANVAS_OWNER"),
    (lambda doc: doc["nodes"][0].update(position={"x": math.nan, "y": 0}), "E_CANVAS_NODE"),
])
def test_invalid_graph_never_changes_head_or_revision_history(canvas_service, mutate, code):
    service = canvas_service
    session_id = create_project(service.client)
    store = CreationCanvasStore(service.db, service.ctx)
    saved = store.save(session_id, "canvas-book-01", session_id, "single-user-local", 0,
                       fixture_document(session_id))
    draft = copy.deepcopy(saved)
    mutate(draft)
    before = service.db._conn.total_changes
    with pytest.raises(SessionError) as failure:
        store.save(session_id, "canvas-book-01", session_id, "single-user-local", 1, draft)
    assert failure.value.code == code
    assert service.db._conn.total_changes == before
    assert store.get(session_id, "canvas-book-01", session_id) == saved


def test_canvas_requires_existing_agent_owner_and_matching_project_id(canvas_service):
    client = canvas_service.client
    mix_session = create_project(client, "mix")
    prefix = f"/api/v1/projects/{mix_session}/canvases/canvas-book-01"
    document = fixture_document(mix_session)
    rejected = client.put(prefix, json={"project_id": mix_session, "owner_scope": "single-user-local",
                                        "expected_revision": 0, "document": document})
    assert rejected.status_code == 409
    agent_session = create_project(client)
    wrong_document = fixture_document(agent_session)
    rejected = client.put(f"/api/v1/projects/{agent_session}/canvases/canvas-book-01",
                          json={"project_id": "another-project", "owner_scope": "single-user-local",
                                "expected_revision": 0, "document": wrong_document})
    assert rejected.status_code == 409
    invalid_owner = client.put(f"/api/v1/projects/{agent_session}/canvases/canvas-book-01",
                               json={"project_id": agent_session, "owner_scope": "team",
                                     "expected_revision": 0, "document": wrong_document})
    assert invalid_owner.status_code == 409


def test_canvas_api_requires_existing_bearer_session(canvas_service):
    client = canvas_service.client
    session_id = create_project(client)
    path = f"/api/v1/projects/{session_id}/canvases/canvas-book-01?project_id={session_id}"
    client.headers.pop("Authorization", None)
    assert client.get(path).status_code == 401


def test_canvas_project_archive_hides_and_restores_saved_canvases(canvas_service):
    client = canvas_service.client
    session_id = create_project(client)
    canvas_path = f"/api/v1/projects/{session_id}/canvases/canvas-book-01"
    payload = {"project_id": session_id, "owner_scope": "single-user-local", "expected_revision": 0,
               "document": fixture_document(session_id)}
    saved = client.put(canvas_path, json=payload).json()
    next_document = copy.deepcopy(saved)
    next_document["revision"] = 1
    next_document["nodes"][0]["data"]["title"] = "第二修订"
    second = client.put(canvas_path, json={**payload, "expected_revision": 1, "document": next_document})
    assert second.status_code == 200 and second.json()["revision"] == 2
    project = client.get(f"/api/v1/projects/{session_id}").json()
    archived = client.put(f"/api/v1/projects/{session_id}/archive",
                          json={"archived": True, "revision": project["index_revision"]})
    assert archived.status_code == 200
    assert client.get(canvas_path, params={"project_id": session_id}).status_code == 404
    assert client.get(canvas_path + "/revisions/1", params={"project_id": session_id}).status_code == 404
    assert canvas_service.db.query_one(
        "SELECT COUNT(*) AS n FROM creation_canvas_revisions WHERE session_id=?", (session_id,))['n'] == 2
    assert client.get(f"/api/v1/projects/{session_id}/canvases", params={"project_id": session_id}).json()["canvases"] == []
    with pytest.raises(SessionError) as rejected:
        CreationCanvasStore(canvas_service.db, canvas_service.ctx).restore(session_id, "canvas-book-01", session_id, 2)
    assert rejected.value.code == "E_PROJECT_ARCHIVED"
    restored_project = client.put(f"/api/v1/projects/{session_id}/archive",
                                  json={"archived": False, "revision": archived.json()["index_revision"]})
    assert restored_project.status_code == 200
    assert CreationCanvasStore(canvas_service.db, canvas_service.ctx).restore(session_id, "canvas-book-01", session_id, 2) == second.json()
    assert client.get(canvas_path, params={"project_id": session_id}).json() == second.json()


def test_canvas_history_survives_revision_delete_and_permanent_project_delete_cascades(canvas_service):
    service = canvas_service
    client = service.client
    session_id = create_project(client)
    path = f"/api/v1/projects/{session_id}/canvases/canvas-book-01"
    saved = CreationCanvasStore(service.db, service.ctx).save(session_id, "canvas-book-01", session_id, "single-user-local",
                                                   0, fixture_document(session_id))
    project = client.get(f"/api/v1/projects/{session_id}").json()
    client.put(f"/api/v1/projects/{session_id}/open",
               json={"expected_revision": 0, "current_session_id": ""})
    selected = client.get("/api/v1/agent/selection/agent").json()
    client.post("/api/v1/agent/selection/agent/clear", json={"expected_revision": selected["revision"]})
    deleted = client.delete(f"/api/v1/projects/{session_id}", params={
        "revision": project["index_revision"], "client_request_id": "delete-canvas-project"})
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"] is True
    assert service.db.query_one("SELECT 1 FROM agent_sessions WHERE session_id=?", (session_id,)) is None
    assert service.db.query_one("SELECT 1 FROM creation_canvases WHERE canvas_id=?", ("canvas-book-01",)) is None
    assert service.db.query_one("SELECT 1 FROM creation_canvas_revisions WHERE canvas_id=?", ("canvas-book-01",)) is None
    assert saved["revision"] == 1
    assert client.delete(f"/api/v1/projects/{session_id}", params={
        "revision": project["index_revision"], "client_request_id": "delete-canvas-project"}).json()["replay"] is True


def test_each_session_can_own_the_same_canvas_identifier(canvas_service):
    service = canvas_service
    client = service.client
    first, second = create_project(client), create_project(client)
    for session_id, title in ((first, "第一个作品"), (second, "第二个作品")):
        document = fixture_document(session_id)
        document["nodes"][0]["data"]["title"] = title
        response = client.put(f"/api/v1/projects/{session_id}/canvases/canvas-book-01", json={
            "project_id": session_id, "owner_scope": "single-user-local", "expected_revision": 0,
            "document": document})
        assert response.status_code == 200
    assert client.get(f"/api/v1/projects/{first}/canvases/canvas-book-01",
                      params={"project_id": first}).json()["nodes"][0]["data"]["title"] == "第一个作品"
    assert client.get(f"/api/v1/projects/{second}/canvases/canvas-book-01",
                      params={"project_id": second}).json()["nodes"][0]["data"]["title"] == "第二个作品"


def test_canvas_database_rollback_leaves_head_and_revision_history_unchanged(canvas_service):
    service = canvas_service
    session_id = create_project(service.client)
    store = CreationCanvasStore(service.db, service.ctx)
    saved = store.save(session_id, "canvas-book-01", session_id, "single-user-local", 0,
                       fixture_document(session_id))
    second = copy.deepcopy(saved)
    second["revision"] = 1
    second["nodes"][0]["data"]["title"] = "Atomic second revision"
    original_execute = service.db.execute

    def fail_revision_insert(sql, params=()):
        if sql.lstrip().startswith("INSERT INTO creation_canvas_revisions"):
            raise RuntimeError("injected revision history insert failure")
        return original_execute(sql, params)

    service.db.execute = fail_revision_insert
    try:
        with pytest.raises(RuntimeError, match="injected revision history insert failure"):
            store.save(session_id, "canvas-book-01", session_id, "single-user-local", 1, second)
    finally:
        service.db.execute = original_execute
    assert CreationCanvasStore(service.db, service.ctx).get(session_id, "canvas-book-01", session_id) == saved
    assert service.db.query_one("PRAGMA integrity_check")[0] == "ok"
    assert service.db.query("PRAGMA foreign_key_check") == []
    assert [row["revision"] for row in service.db.query(
        "SELECT revision FROM creation_canvas_revisions WHERE session_id=? ORDER BY revision", (session_id,))] == [1]
