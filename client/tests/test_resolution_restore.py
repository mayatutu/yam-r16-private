"""Offline resolution contracts; no device constructors or network."""
import json
from types import SimpleNamespace
import numpy as np
import pytest
from colosseum_client.continuous_recording import _source_resolution, validate_continuous
from colosseum_client.roboeval import RoboEvalRecorder

@pytest.mark.parametrize('sizes', [[(640,480),(1280,720)],[(640,480),(320,240)]])
def test_camera_or_segment_resolution_mismatch(monkeypatch,tmp_path,sizes):
    from colosseum_client import roboeval_compact
    monkeypatch.setattr(roboeval_compact,'probe',lambda p: {'streams':[dict(codec_type='video',width=sizes[int(p.stem)][0],height=sizes[int(p.stem)][1])]})
    with pytest.raises(ValueError,match='dimensions'):
        _source_resolution(tmp_path,[dict(video_path='0.mp4'),dict(video_path='1.mp4')])

@pytest.mark.parametrize('version',[1,2])
def test_old_versions_do_not_accept_480p(version,tmp_path):
    marker={'continuous_recording':dict(version=version,state_hz=100,training_video_fps=100,source_video_fps=30,source_resolution=[640,480])}
    with pytest.raises(ValueError,match='resolution'):
        validate_continuous(tmp_path,marker,states=[],frames=[])

def test_new_capture_rejects_old_shape():
    recorder=RoboEvalRecorder.__new__(RoboEvalRecorder);recorder.continuous=True
    with pytest.raises(ValueError,match='640x480'):
        recorder._write_video('head_image',dict(received_monotonic_s=1.,source_timestamp_ms=0.,pixels=np.zeros((720,1280,3),np.uint8)))
