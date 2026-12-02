import cv2
import numpy as np
import pytest
from colosseum_policy_server import colosseum_pb2 as pb
from colosseum_policy_server.model_adapters.observation import _rgb


def frame():
    rgb=np.random.default_rng(42).integers(0,256,(720,1280,3),dtype=np.uint8)
    ok,encoded=cv2.imencode('.png',cv2.cvtColor(rgb,cv2.COLOR_RGB2BGR))
    assert ok
    return rgb,pb.Image(sensor_id='head_image',width=1280,height=720,encoding=pb.PNG,data=encoded.tobytes())


def test_native_png_decode_is_rgb_and_pixel_exact():
    rgb,image=frame()
    np.testing.assert_array_equal(_rgb(image,'head_image'),rgb)


@pytest.mark.parametrize('kind',['dimensions','corruption','encoding'])
def test_invalid_png_is_rejected_before_use(kind):
    _,image=frame()
    if kind=='dimensions':image.width+=1
    elif kind=='corruption':image.data=b'not PNG'
    else:image.data=image.data[:24]+bytes((16,6))+image.data[26:]
    with pytest.raises(ValueError,match='invalid PNG'):_rgb(image,'head_image')
