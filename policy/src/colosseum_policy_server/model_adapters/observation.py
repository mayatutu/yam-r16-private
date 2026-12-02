"""Shared wire observation decoding; no robot or model assumptions."""
import numpy as np
import struct
from .. import colosseum_pb2 as pb
from ..tensors import tensor_to_numpy

def _rgb(image: pb.Image | None, sensor_id: str) -> np.ndarray:
    if image is None or image.width < 1 or image.height < 1:
        raise ValueError(f"invalid RGB sensor {sensor_id}")
    if image.encoding == pb.PNG:
        import cv2  # Existing model runtime dependency; the Policy venv has no Pillow.
        try:
            data = image.data
            if (len(data) < 33 or data[:8] != b'\x89PNG\r\n\x1a\n' or data[12:16] != b'IHDR'
                    or struct.unpack('>II', data[16:24]) != (image.width, image.height)
                    or data[24:26] != bytes((8, 2))
                    or image.width * image.height * 3 > 32 * 1024 * 1024):
                raise ValueError('PNG dimensions or channels differ from declared RGB sensor')
            decoded = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
            if decoded is None or decoded.shape != (image.height, image.width, 3) or decoded.dtype != np.uint8:
                raise ValueError('Invalid decoded PNG')
            return cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB)
        except (ValueError, cv2.error) as error:
            raise ValueError(f'invalid PNG sensor {sensor_id}') from error
    if image.encoding != pb.RAW_RGB or len(image.data) != image.width * image.height * 3:
        raise ValueError(f"invalid RGB sensor {sensor_id}")
    return np.frombuffer(image.data, dtype=np.uint8).reshape(image.height, image.width, 3).copy()


def _state(observation: pb.Observation, name: str, shape: tuple[int, ...]) -> np.ndarray:
    if name not in observation.state:
        raise ValueError(f"observation is missing {name}")
    value = np.asarray(tensor_to_numpy(observation.state[name]), dtype=np.float32).reshape(-1)
    if value.shape != shape or not np.isfinite(value).all():
        raise ValueError(f"invalid observation state {name}")
    return value
