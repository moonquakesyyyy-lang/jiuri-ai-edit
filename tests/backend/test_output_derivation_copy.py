from jiuri.output_derivation import derive_output_plan, prepare_output_derivation, validate_binding
from jiuri.project_copy_service import ProjectCopyService
from jiuri.project_space_service import ProjectSpaceService
from test_creation_flow_safety import creation
from test_output_derivation import seed, payload


def test_derived_plan_copy_retains_parent_proofs_and_task_reference(creation):
    sessions = creation.sessions
    seed(creation)
    prepared = prepare_output_derivation(sessions, creation.sid, 'parent-task', 1)
    original = derive_output_plan(sessions, creation.sid, payload(prepared))['plan']
    copier = ProjectCopyService(sessions.ctx)
    detail = ProjectSpaceService(sessions.ctx).detail(creation.sid)
    copied = copier.copy(creation.sid, {'base_revision': detail['index_revision'],
        'source_version': copier.version(creation.sid), 'client_request_id': 'copy-derived'})
    target = copied['session_id']
    plan = sessions.current_plan(target)
    assert plan['source']['output_derivation'] == original['source']['output_derivation']
    assert validate_binding(sessions, target, plan) is None
    request = sessions._task_request(sessions._row(target), plan, 'preview', 1)
    assert request['protected_outputs'] == prepared['source_version']['protected_outputs']
    assert sessions.current_plan(creation.sid) == original
