import json
from recording_quality import capture_quality


def test_score_completion_does_not_certify_failed_capture(tmp_path):
    (tmp_path/'recording-context.json').write_text(json.dumps(dict(roboeval_required=True)))
    meta=tmp_path/'roboeval/meta/roboeval';meta.mkdir(parents=True)
    (meta/'status.json').write_text(json.dumps(dict(complete=False,counts=dict(states=4,frames=5),error='stale')))
    quality=capture_quality(tmp_path)
    assert not quality['complete'] and quality['counts']['frames']==5
    (meta/'status.json').write_text(json.dumps(dict(complete=True,quality_issues=dict(left=dict(count=1)))))
    assert not capture_quality(tmp_path)['complete']
    (meta/'status.json').write_text(json.dumps(dict(complete=True)))
    assert capture_quality(tmp_path)['complete']
    assert '回读验收' in capture_quality(tmp_path)['message']


def test_legacy_and_missing_capture_are_distinguished(tmp_path):
    assert capture_quality(tmp_path) is None
    (tmp_path/'recording-context.json').write_text(json.dumps(dict(roboeval_required=False)))
    assert capture_quality(tmp_path) is None
    (tmp_path/'recording-context.json').write_text(json.dumps(dict(roboeval_required=True)))
    assert not capture_quality(tmp_path)['complete']


def test_raw_capture_completion_requires_separate_training_interval_report(tmp_path):
    (tmp_path/'recording-context.json').write_text(json.dumps(dict(roboeval_required=True)))
    meta=tmp_path/'roboeval/meta/roboeval';meta.mkdir(parents=True)
    (meta/'status.json').write_text(json.dumps(dict(complete=True,completion_scope='raw_capture_integrity',
        quality_issues={'left':{'count':1}},error=None)))
    assert not capture_quality(tmp_path)['complete']
    (tmp_path/'continuity-quality.json').write_text(json.dumps(dict(complete=True)))
    assert capture_quality(tmp_path)['complete']
    (tmp_path/'continuity-quality.json').write_text(json.dumps(dict(complete=False,error='left: 1 grid source exceeds 20 ms')))
    quality=capture_quality(tmp_path)
    assert not quality['complete'] and '20 ms' in quality['message']


def test_scored_quality_failure_can_restart_only_with_archive_mode(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from runtime import Runtime
    import error_recovery
    from fastapi import HTTPException
    import pytest
    root=tmp_path/'ev_test';run=root/'run_a';run.mkdir(parents=True)
    document=dict(assignment=dict(id='ev_test',runs=[dict(id='run_a')]),result=dict(feedback='saved'))
    (root/'manifest.json').write_text(json.dumps(document))
    (run/'recording-context.json').write_text(json.dumps(dict(roboeval_required=True)))
    calls=[]
    monkeypatch.setattr(error_recovery,'cleanup',lambda *args:calls.append('archive cleanup'))
    runtime=Runtime.__new__(Runtime);runtime.root=tmp_path
    runtime.station=SimpleNamespace(robot='yam',data={})
    runtime.store=SimpleNamespace(get=lambda eid:dict(robot='yam',confirmed_at=None,intent=None),discard=lambda eid:calls.append('discard'))
    runtime.c=SimpleNamespace(recording=lambda:False,HTTPException=HTTPException,
        rv=SimpleNamespace(JOBS={},busy=lambda eid:False,load=lambda eid:document),
        S=SimpleNamespace(run=dict(eval_id=None,phase='idle'),set_run=lambda **kw:None),
        reset_run=lambda:None,CONFIG=SimpleNamespace(max_trial_steps=800))
    with pytest.raises(HTTPException):runtime.restart_failed('ev_test')
    assert not calls
    runtime.station.data['preserve_failed_captures']=True
    assert runtime.restart_failed('ev_test')['cleanup_complete']
    assert calls==['archive cleanup','discard']
    assert json.loads((root/'manifest.json').read_text())['result']==document['result']
