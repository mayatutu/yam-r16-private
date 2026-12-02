import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from runtime import Runtime
from station import Station
from task_annotations import difficulty, save_difficulty


@pytest.mark.parametrize('enabled',[False,True])
def test_isolated_yam_can_enable_task_difficulty_without_maintenance(enabled):
    runtime=Runtime.__new__(Runtime)
    runtime.station=Station(Path('station.yaml'),dict(robot='yam',maintenance={},task_difficulty_enabled=enabled))
    runtime.c=SimpleNamespace(ev=SimpleNamespace())
    assert runtime.task_difficulty_enabled is enabled
    assert not runtime.station.official_gui


def test_task_difficulty_save_keeps_both_runs_and_existing_scores(tmp_path):
    document=dict(assignment=dict(runs=[dict(id='run_a'),dict(id='run_b')]),
                  result=dict(scores=dict(A=25,B=10),preference='A',feedback='saved comment'))
    path=tmp_path/'manifest.json';path.write_text(json.dumps(document))
    save_difficulty(tmp_path,difficulty('4'))
    updated=json.loads(path.read_text())
    assert updated==dict(document,task_difficulty=4,task_difficulty_scale=10)
    for invalid in (0,11,2.5,True):
        with pytest.raises(ValueError):difficulty(invalid)


def test_physical_delivery_locks_existing_difficulty(tmp_path):
    document=dict(assignment=dict(runs=[dict(id='run_a')]),task_difficulty=4)
    path=tmp_path/'manifest.json';path.write_text(json.dumps(document))
    marker=tmp_path/'run_a/export_physical_30hz/lerobot/meta/colosseum.json'
    marker.parent.mkdir(parents=True);marker.write_text(json.dumps({'task_difficulty':4}))
    before=path.read_bytes()
    with pytest.raises(ValueError,match='cannot change'):
        save_difficulty(tmp_path,5)
    assert path.read_bytes()==before
