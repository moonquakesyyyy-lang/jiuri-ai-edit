from jiuri.creation_flow import digest
from jiuri.project_copy_service import ProjectCopyService
from jiuri.project_space_service import ProjectSpaceService
from jiuri.sentence_edit import SentenceEditService
from test_creation_flow_safety import creation
from test_sentence_subtitle_import import seed


def test_copied_sentence_origin_matches_copied_subtitle(creation):
    service, payload, original = seed(creation)
    source = service.import_subtitle(creation.sid, payload)
    context = creation.sessions.ctx
    projects = ProjectSpaceService(context)
    copier = ProjectCopyService(context)
    detail = projects.detail(creation.sid)
    copied = copier.copy(creation.sid, {'base_revision': detail['index_revision'],
        'source_version': copier.version(creation.sid), 'client_request_id': 'copy-subtitle-source'})
    target_sid = copied['session_id']
    subtitle = creation.sessions._subtitle_documents().get(target_sid)
    sentence = SentenceEditService(creation.sessions).document(target_sid, 'asset-safety')
    assert subtitle['source_binding'] == original['source_binding']
    assert sentence['source_binding'] == source['source_binding']
    assert sentence['origin']['document_id'] == subtitle['document_id']
    assert sentence['origin']['document_id'] != original['document_id']
    assert sentence['origin']['digest'] == digest(subtitle)
    assert service.document(creation.sid, 'asset-safety') == source
