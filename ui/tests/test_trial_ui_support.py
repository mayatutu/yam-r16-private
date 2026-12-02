import json
from pathlib import Path

import pytest

from trial_ui_support import request_allowed, preserve_then_cleanup


@pytest.mark.parametrize('action', ['restart','save'])
def test_local_review_actions_allowed(action):
    assert request_allowed('POST','/api/evals/ev_test',dict(action=action))


@pytest.mark.parametrize('action', ['submit','discard','upload',None])
def test_other_mutations_remain_blocked(action):
    assert not request_allowed('POST','/api/evals/ev_test',dict(action=action))
    assert not request_allowed('POST','/api/maintenance/restart_policy')


def test_archive_is_verified_before_cleanup_and_corruption_blocks_deletion(tmp_path):
    root=tmp_path/'eval_runs';folder=root/'ev_test';folder.mkdir(parents=True)
    (folder/'manifest.json').write_text(json.dumps({'error_recovery':{'cleanup_complete':False}}))
    data=folder/'states.jsonl';data.write_text('real-source-record\n')
    calls=[]
    def cleanup(root,eid,store):
        assert (tmp_path/'failed-recordings'/eid/'states.jsonl').read_bytes()==data.read_bytes()
        calls.append(eid)
    preserve_then_cleanup(cleanup,root,'ev_test',None)
    assert calls==['ev_test']
    (tmp_path/'failed-recordings/ev_test/states.jsonl').write_text('corrupted')
    with pytest.raises(ValueError,match='Archive verification failed'):
        preserve_then_cleanup(cleanup,root,'ev_test',None)
    assert calls==['ev_test'] and data.read_text()=='real-source-record\n'


def test_request_body_survives_real_middleware():
    fastapi=pytest.importorskip('fastapi')
    from fastapi.testclient import TestClient
    from fastapi.responses import JSONResponse
    app=fastapi.FastAPI()
    @app.middleware('http')
    async def restrict(request,call_next):
        body=await request.json() if request.method=='POST' else None
        if not request_allowed(request.method,request.url.path,body):
            return JSONResponse({'detail':'blocked'},status_code=403)
        return await call_next(request)
    @app.post('/api/evals/{eid}')
    def action(eid: str,body: dict):return body
    with TestClient(app) as client:
        assert client.post('/api/evals/ev_test',json={'action':'save','feedback':'example'}).json()=={'action':'save','feedback':'example'}
        assert client.post('/api/evals/ev_test',json={'action':'submit'}).status_code==403


def test_real_cleanup_keeps_verified_capture_and_is_idempotent(tmp_path):
    import error_recovery
    from types import SimpleNamespace
    root=tmp_path/'eval_runs'; folder=root/'ev_test'; run=folder/'run_a'
    run.mkdir(parents=True)
    (run/'states.parquet').write_bytes(b'raw-capture-evidence')
    (folder/'manifest.json').write_text(json.dumps(dict(
        assignment=dict(id='ev_test',runs=[dict(id='run_a')]),
        error_recovery=dict(mode='local_restart',cleanup_complete=False))))
    store=SimpleNamespace(get=lambda eid:dict(confirmed_at=None,intent=None))
    preserve_then_cleanup(error_recovery.cleanup,root,'ev_test',store)
    assert not run.exists()
    archived=tmp_path/'failed-recordings/ev_test/run_a/states.parquet'
    assert archived.read_bytes()==b'raw-capture-evidence'
    assert json.loads((folder/'manifest.json').read_text())['error_recovery']['cleanup_complete']
    preserve_then_cleanup(error_recovery.cleanup,root,'ev_test',store)
    assert archived.read_bytes()==b'raw-capture-evidence'
