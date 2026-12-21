from __future__ import annotations

import json
import math
import re

from .agent_session_service import SessionError, now_iso


NODE_TYPES = {"asset", "storyboard", "generation", "review", "character"}
NODE_ACTIONS = {
    "asset": {"inspect_materials"},
    "storyboard": {"analyze_reference", "propose_plan"},
    "generation": {"preview"},
    "review": {"prepare_render"},
    "character": set(),
}
MAX_NODES = 5000
MAX_EDGES = 10000
MAX_REVISION = 2**53 - 1


def _fail(code: str, message: str, status: int = 422, detail: str = ""):
    raise SessionError(code, message, status, detail)


def _safe_integer(value) -> bool:
    return type(value) is int and 0 <= value <= MAX_REVISION


def _coordinate(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and -1e7 <= value <= 1e7


def validate_document(session_id: str, project_id: str, canvas_id: str, document) -> dict:
    if not isinstance(document, dict):
        _fail("E_CANVAS_DOCUMENT", "画布文档必须为对象")
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        _fail("E_CANVAS_SCHEMA", "画布版本不受支持")
    if (document.get("canvas_id") != canvas_id or document.get("project_id") != project_id
            or document.get("session_id") != session_id
            or document.get("owner_scope") != "single-user-local"):
        _fail("E_CANVAS_OWNER", "画布归属与当前作品不一致", 409)
    revision = document.get("revision")
    if not _safe_integer(revision):
        _fail("E_CANVAS_REVISION", "画布修订号无效")
    nodes = document.get("nodes")
    edges = document.get("edges")
    if not isinstance(nodes, list) or len(nodes) > MAX_NODES:
        _fail("E_CANVAS_LIMIT", "节点数量超过画布上限")
    if not isinstance(edges, list) or len(edges) > MAX_EDGES:
        _fail("E_CANVAS_LIMIT", "连线数量超过画布上限")

    node_ids: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
            _fail("E_CANVAS_NODE", "节点结构无效")
        node_id = node["id"]
        if node_id in node_ids:
            _fail("E_CANVAS_NODE_ID", "节点编号不能重复")
        if node_id.startswith("synthetic-"):
            _fail("E_CANVAS_SYNTHETIC", "工程压力图不能保存到画布", 409)
        node_ids.add(node_id)
        node_type = node.get("type")
        position = node.get("position")
        data = node.get("data")
        if (not isinstance(node_type, str) or node_type not in NODE_TYPES or not isinstance(position, dict)
                or not _coordinate(position.get("x")) or not _coordinate(position.get("y"))
                or not isinstance(data, dict) or not isinstance(data.get("title"), str)
                or not isinstance(data.get("description"), str)
                or not _safe_integer(data.get("revision")) or data["revision"] < 1
                or data.get("status") not in ("ready", "blocked", "pending", "fixture-complete")
                or not isinstance(data.get("refs"), list)
                or any(not isinstance(ref, str) for ref in data["refs"])):
            _fail("E_CANVAS_NODE", "节点字段无效")

    edge_ids: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    adjacency = {node_id: [] for node_id in node_ids}
    indegree = {node_id: 0 for node_id in node_ids}
    for edge in edges:
        if not isinstance(edge, dict):
            _fail("E_CANVAS_EDGE", "连线结构无效")
        edge_id = edge.get("id")
        source = edge.get("source")
        target = edge.get("target")
        if not isinstance(edge_id, str) or not edge_id or edge_id.startswith("synthetic-"):
            _fail("E_CANVAS_EDGE_ID", "连线编号无效")
        pair = (source, target)
        if (edge_id in edge_ids or not isinstance(source, str) or not isinstance(target, str)
                or source not in node_ids or target not in node_ids
                or source == target or pair in pairs):
            _fail("E_CANVAS_EDGE", "连线端点、编号或关系无效")
        if edge.get("type", "smoothstep") != "smoothstep" or not isinstance(edge.get("label", ""), str):
            _fail("E_CANVAS_EDGE", "连线类型或标签无效")
        edge_ids.add(edge_id)
        pairs.add(pair)
        adjacency[source].append(target)
        indegree[target] += 1

    ready = [node_id for node_id, count in indegree.items() if count == 0]
    visited = 0
    while ready:
        current = ready.pop()
        visited += 1
        for target in adjacency[current]:
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
    if visited != len(node_ids):
        _fail("E_CANVAS_CYCLE", "连线不能形成循环依赖")
    try:
        return json.loads(json.dumps(document, ensure_ascii=False, sort_keys=True, allow_nan=False))
    except (TypeError, ValueError, RecursionError):
        _fail("E_CANVAS_DOCUMENT", "画布包含无法保存的值")


class CreationCanvasStore:
    def __init__(self, db, ctx=None):
        self.db = db
        self.ctx = ctx

    @staticmethod
    def _identity(session_id, canvas_id, project_id):
        if not all(isinstance(value, str) and value.strip() for value in (session_id, canvas_id, project_id)):
            _fail("E_CANVAS_IDENTITY", "会话、项目和画布编号不能为空", 400)
        if not re.fullmatch(r"canvas-[A-Za-z0-9_-]{1,121}", canvas_id):
            _fail("E_CANVAS_IDENTITY", "画布编号无效", 400)

    def _owner(self, tx, session_id, project_id):
        if project_id != session_id:
            _fail("E_CANVAS_OWNER", "作品 ID 须与所属会话一致", 409)
        session = tx.query_one("SELECT s.workspace,i.archived FROM agent_sessions s LEFT JOIN project_space_index i "
                               "ON i.session_id=s.session_id WHERE s.session_id=?", (session_id,))
        if session is None:
            _fail("E_SESSION_NOT_FOUND", "作品不存在", 404)
        if session["workspace"] != "agent":
            _fail("E_CANVAS_OWNER", "当前工作区不接受创作画布", 409)
        if session["archived"] is None:
            _fail("E_PROJECT_NOT_FOUND", "作品索引不存在", 404)
        return session

    def _mutation_service(self):
        from .project_space_service import ProjectSpaceService

        sessions = getattr(self.ctx, "agent_sessions", None)
        if sessions is None:
            _fail("E_CANVAS_UNAVAILABLE", "画布会话服务尚未初始化", 503)
        return ProjectSpaceService(self.ctx, sessions)

    def _require_editable(self, tx, projects, session_id, project_id):
        if self._owner(tx, session_id, project_id)["archived"]:
            _fail("E_PROJECT_ARCHIVED", "请先恢复作品后再编辑画布", 409)
        if projects._busy(projects._row(session_id)):
            _fail("E_PROJECT_BUSY", "当前作品存在待完成操作，暂不能编辑画布", 409)

    @staticmethod
    def _check_revision(expected, current):
        if current != expected:
            _fail("E_CANVAS_REVISION_CONFLICT", "画布已在其他窗口更新，请重新读取", 409,
                  json.dumps({"expected_revision": expected, "current_revision": current}))

    def require_execution_scope(self, session_id: str, canvas_id: str, project_id: str):
        self._identity(session_id, canvas_id, project_id)
        if self._owner(self.db, session_id, project_id)["archived"]:
            _fail("E_PROJECT_ARCHIVED", "请先恢复作品再查看画布执行记录", 409)

    def validate_execution(self, session_id: str, binding: dict):
        document = self.get(session_id, binding["canvas_id"], session_id)
        if document is None:
            _fail("E_CANVAS_NOT_FOUND", "画布不存在", 404)
        self._check_revision(binding["canvas_revision"], document["revision"])
        node = next((item for item in document["nodes"] if item["id"] == binding["node_id"]), None)
        if node is None:
            _fail("E_CANVAS_NODE_NOT_FOUND", "执行节点不存在", 404)
        if node["data"]["revision"] != binding["node_revision"]:
            _fail("E_CANVAS_NODE_REVISION_CONFLICT", "执行节点已修改，请重新核对", 409)
        if binding["action"] not in NODE_ACTIONS[node["type"]]:
            _fail("E_CANVAS_NODE_ACTION", "当前节点不支持该创作动作", 422)
        self._require_editable(self.db, self._mutation_service(), session_id, session_id)

    def get(self, session_id: str, canvas_id: str, project_id: str) -> dict | None:
        self._identity(session_id, canvas_id, project_id)
        with self.db.transaction() as tx:
            if self._owner(tx, session_id, project_id)["archived"]:
                return None
            row = tx.query_one(
                "SELECT c.revision,c.document_json,r.document_json AS latest_json FROM creation_canvases c "
                "LEFT JOIN creation_canvas_revisions r ON r.session_id=c.session_id AND r.canvas_id=c.canvas_id "
                "AND r.revision=c.revision WHERE c.canvas_id=? AND c.session_id=? AND c.project_id=? AND c.archived=0",
                (canvas_id, session_id, project_id))
            if row is None:
                return None
            if row["latest_json"] != row["document_json"]:
                _fail("E_CANVAS_HISTORY_CORRUPT", "画布最新修订历史不完整", 500)
            value = json.loads(row["document_json"])
            if value.get("revision") != int(row["revision"]):
                _fail("E_CANVAS_HEAD_CORRUPT", "画布当前修订头与文档不一致", 500)
            return value

    def save(self, session_id: str, canvas_id: str, project_id: str,
             owner_scope: str, expected_revision: int, document: dict) -> dict:
        self._identity(session_id, canvas_id, project_id)
        if owner_scope != "single-user-local":
            _fail("E_CANVAS_OWNER", "画布所有者不受支持", 409)
        if not _safe_integer(expected_revision) or expected_revision == MAX_REVISION:
            _fail("E_CANVAS_REVISION", "expected_revision 无效", 400)
        if not isinstance(document, dict) or document.get("revision") != expected_revision:
            _fail("E_CANVAS_REVISION", "文档修订号与 expected_revision 不一致", 400)
        value = validate_document(session_id, project_id, canvas_id, document)
        projects = self._mutation_service()
        with projects.sessions._lock, self.db.transaction() as tx:
            self._require_editable(tx, projects, session_id, project_id)
            head = tx.query_one("SELECT revision,archived FROM creation_canvases WHERE canvas_id=? AND session_id=? AND project_id=?",
                                (canvas_id, session_id, project_id))
            if head and head["archived"]:
                _fail("E_CANVAS_ARCHIVED", "画布已归档，请先恢复后保存", 409)
            current = int(head["revision"]) if head else 0
            self._check_revision(expected_revision, current)
            revision = current + 1
            value["revision"] = revision
            serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            stamp = now_iso()
            if head is None:
                tx.execute("INSERT INTO creation_canvases(canvas_id,session_id,project_id,owner_scope,revision,document_json,updated_at) "
                           "VALUES(?,?,?,?,?,?,?)", (canvas_id, session_id, project_id, owner_scope, revision, serialized, stamp))
            else:
                updated = tx.execute("UPDATE creation_canvases SET revision=?,document_json=?,updated_at=? "
                                     "WHERE canvas_id=? AND session_id=? AND project_id=? AND revision=?",
                                     (revision, serialized, stamp, canvas_id, session_id, project_id, current))
                if updated.rowcount != 1:
                    _fail("E_CANVAS_REVISION_CONFLICT", "画布已在其他窗口更新，请重新读取", 409)
            tx.execute("INSERT INTO creation_canvas_revisions(canvas_id,revision,session_id,document_json,created_at) "
                       "VALUES(?,?,?,?,?)", (canvas_id, revision, session_id, serialized, stamp))
            tx.execute("UPDATE agent_sessions SET updated_at=? WHERE session_id=?", (stamp, session_id))
            return value

    def create_initial(self, session_id: str, canvas_id: str, project_id: str,
                       owner_scope: str, document: dict) -> dict:
        return self.save(session_id, canvas_id, project_id, owner_scope, 0, document)

    def list(self, session_id: str, project_id: str) -> list[dict]:
        if not all(isinstance(value, str) and value.strip() for value in (session_id, project_id)):
            _fail("E_CANVAS_IDENTITY", "会话和项目编号不能为空", 400)
        with self.db.transaction() as tx:
            if self._owner(tx, session_id, project_id)["archived"]:
                return []
            rows = tx.query("SELECT document_json FROM creation_canvases "
                            "WHERE session_id=? AND project_id=? AND archived=0 ORDER BY updated_at DESC,canvas_id",
                            (session_id, project_id))
            return [json.loads(row["document_json"]) for row in rows]

    def snapshot(self, session_id: str, canvas_id: str, project_id: str) -> dict | None:
        self._identity(session_id, canvas_id, project_id)
        with self.db.transaction() as tx:
            if self._owner(tx, session_id, project_id)["archived"]:
                return None
            head = tx.query_one("SELECT * FROM creation_canvases WHERE session_id=? AND canvas_id=? AND project_id=?",
                                (session_id, canvas_id, project_id))
            if head is None:
                return None
            revisions = tx.query("SELECT revision,document_json FROM creation_canvas_revisions "
                                 "WHERE session_id=? AND canvas_id=? ORDER BY revision", (session_id, canvas_id))
            history = [json.loads(row["document_json"]) for row in revisions]
            if (len(revisions) != head["revision"]
                    or any(row["revision"] != index for index, row in enumerate(revisions, start=1))
                    or revisions[-1]["document_json"] != head["document_json"]):
                _fail("E_CANVAS_HISTORY_CORRUPT", "画布修订历史不连续", 500)
            document = json.loads(head["document_json"])
            if document.get("revision") != int(head["revision"]):
                _fail("E_CANVAS_HEAD_CORRUPT", "画布当前修订头与文档不一致", 500)
            return {"canvas_id": canvas_id, "project_id": project_id, "session_id": session_id,
                    "owner_scope": head["owner_scope"], "revision": int(head["revision"]),
                    "archived": bool(head["archived"]), "document": document, "history": history,
                    "updated_at": head["updated_at"]}

    def delete_session(self, tx, session_id: str):
        tx.execute("UPDATE creation_canvases SET archived=1 WHERE session_id=? AND archived=0", (session_id,))
        tx.execute("DELETE FROM creation_canvas_revisions WHERE session_id=?", (session_id,))
        tx.execute("DELETE FROM creation_canvases WHERE session_id=?", (session_id,))

    def delete(self, session_id: str, canvas_id: str, project_id: str, expected_revision: int) -> bool:
        self._identity(session_id, canvas_id, project_id)
        if not _safe_integer(expected_revision) or expected_revision < 1:
            _fail("E_CANVAS_REVISION", "expected_revision 须为正整数", 400)
        projects = self._mutation_service()
        with projects.sessions._lock, self.db.transaction() as tx:
            self._require_editable(tx, projects, session_id, project_id)
            head = tx.query_one("SELECT revision FROM creation_canvases WHERE canvas_id=? AND session_id=? AND project_id=? AND archived=0",
                                (canvas_id, session_id, project_id))
            if head is None:
                return False
            self._check_revision(expected_revision, head["revision"])
            updated = tx.execute("UPDATE creation_canvases SET archived=1,updated_at=? WHERE canvas_id=? AND session_id=? "
                                 "AND project_id=? AND revision=? AND archived=0",
                                 (now_iso(), canvas_id, session_id, project_id, expected_revision))
            if updated.rowcount != 1:
                _fail("E_CANVAS_REVISION_CONFLICT", "画布已在其他窗口更新，请重新读取", 409)
            return True

    def restore(self, session_id: str, canvas_id: str, project_id: str, expected_revision: int) -> dict | None:
        self._identity(session_id, canvas_id, project_id)
        if not _safe_integer(expected_revision) or expected_revision < 1:
            _fail("E_CANVAS_REVISION", "expected_revision 须为正整数", 400)
        projects = self._mutation_service()
        with projects.sessions._lock, self.db.transaction() as tx:
            self._require_editable(tx, projects, session_id, project_id)
            current = tx.query_one("SELECT revision,document_json,archived FROM creation_canvases "
                                   "WHERE canvas_id=? AND session_id=? AND project_id=?",
                                   (canvas_id, session_id, project_id))
            if current is None:
                return None
            self._check_revision(expected_revision, current["revision"])
            if current["archived"]:
                tx.execute("UPDATE creation_canvases SET archived=0,updated_at=? WHERE session_id=? AND canvas_id=?",
                           (now_iso(), session_id, canvas_id))
            result = json.loads(current["document_json"])
        return result

    def get_revision(self, session_id: str, canvas_id: str, project_id: str, revision: int) -> dict | None:
        self._identity(session_id, canvas_id, project_id)
        if not _safe_integer(revision) or revision < 1:
            _fail("E_CANVAS_REVISION", "revision 须为正整数", 400)
        with self.db.transaction() as tx:
            if self._owner(tx, session_id, project_id)["archived"]:
                return None
            row = tx.query_one("SELECT r.document_json FROM creation_canvas_revisions r JOIN creation_canvases c "
                               "ON c.session_id=r.session_id AND c.canvas_id=r.canvas_id "
                               "WHERE r.canvas_id=? AND r.session_id=? AND r.revision=? AND c.project_id=? AND c.archived=0",
                               (canvas_id, session_id, revision, project_id))
            return json.loads(row["document_json"]) if row else None
