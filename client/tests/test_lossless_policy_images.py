import numpy as np
import pytest
from colosseum_client import colosseum_pb2 as pb
from colosseum_client.robot_interface import RobotObservation
from colosseum_client.robot_runner import protobuf_observation
from colosseum_client.robot_config import RobotClientConfig
from colosseum_policy_server.model_adapters.observation import _rgb


@pytest.mark.parametrize('encoding',['raw_rgb','png'])
def test_full_720p_rgb_roundtrip_preserves_every_pixel(encoding):
    if encoding=='png':pytest.importorskip('cv2',reason='PNG decoder runs in the separate Policy environment')
    pixels=np.random.default_rng(42).integers(0,256,(720,1280,3),dtype=np.uint8)
    obs=RobotObservation({'head_image':pixels},np.arange(12,dtype=np.float32),np.ones(2,dtype=np.float32),np.empty(0))
    message=protobuf_observation(obs,instruction='test',control_step=7,image_encoding=encoding)
    decoded=_rgb(message.sensors[0],'head_image')
    assert np.array_equal(decoded,pixels)
    assert decoded.shape==(720,1280,3)
    assert message.control_step==7 and message.instruction=='test'
    assert message.sensors[0].encoding==(pb.PNG if encoding=='png' else pb.RAW_RGB)


def test_png_decoder_rejects_corruption_and_dimension_mismatch():
    pytest.importorskip('cv2',reason='PNG decoder runs in the separate Policy environment')
    pixels=np.zeros((12,16,3),dtype=np.uint8)
    obs=RobotObservation({'head_image':pixels},np.zeros(12),np.ones(2),np.empty(0))
    frame=protobuf_observation(obs,instruction='test',control_step=0,image_encoding='png').sensors[0]
    frame.width+=1
    with pytest.raises(ValueError,match='invalid PNG'):_rgb(frame,'head_image')
    frame.width-=1;frame.data=b'not a PNG'
    with pytest.raises(ValueError,match='invalid PNG'):_rgb(frame,'head_image')


def test_lossless_encoding_is_explicit_and_requires_local_server():
    assert RobotClientConfig(url='ws://test',token='test',cameras={}).policy_image_encoding=='raw_rgb'
    with pytest.raises(ValueError,match='local policy_server_url'):
        RobotClientConfig(url='ws://test',token='test',cameras={},policy_image_encoding='png')
    with pytest.raises(ValueError,match='raw_rgb or png'):
        RobotClientConfig(url='ws://test',token='test',cameras={},policy_image_encoding='jpeg')
