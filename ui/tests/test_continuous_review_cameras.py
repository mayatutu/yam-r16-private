import json
from types import SimpleNamespace
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from recording_quality import capture_quality
from runtime import Runtime
from colosseum_client.recording import continuous_cameras


def test_review_lists_all_source_cameras_before_training_export(tmp_path):
    run=tmp_path/'ev'/'run';meta=run/'roboeval/meta/roboeval';meta.mkdir(parents=True)
    rows=[]
    for name in ('head_image','left_image','right_image'):
        video=run/'roboeval/videos'/name/'file.mp4';video.parent.mkdir(parents=True);video.write_bytes(b'test')
        rows.append(dict(camera_id=name,video_path=video.relative_to(run/'roboeval').as_posix()))
    pq.write_table(pa.Table.from_pylist(rows),meta/'frames.parquet')
    (run/'policy.json').write_text(json.dumps({}))
    rt=Runtime.__new__(Runtime);rt.root=tmp_path
    rt.original_detail=lambda eid:dict(runs=[dict(id='run',side='A',cams=[],recorded=False)])
    rt.c=SimpleNamespace(rv=SimpleNamespace(load=lambda eid:{}),CAMS=['head_image','left_image','right_image'])
    rt.exported_videos=lambda path:{}
    result=rt.detail('ev')['runs'][0]
    assert result['cams']==['head_image','left_image','right_image'] and result['recorded']
    assert not list(run.rglob('*.png')) and not (run/'lerobot').exists()


def test_source_camera_discovery_rejects_paths_outside_source(tmp_path):
    meta=tmp_path/'roboeval/meta/roboeval';meta.mkdir(parents=True)
    (tmp_path/'outside.mp4').write_bytes(b'test')
    pq.write_table(pa.Table.from_pylist([dict(camera_id='head_image',video_path='../outside.mp4')]),meta/'frames.parquet')
    with pytest.raises(ValueError,match='unsafe'):continuous_cameras(tmp_path)
