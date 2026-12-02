"""Calibration cleanup regression with fake hardware and an in-flight CAN worker."""
import importlib.util
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest
import yaml


@pytest.mark.parametrize('outcome', ['save', 'decline', 'invalid_limits'])
def test_calibration_joins_can_worker_before_socket_close(tmp_path, monkeypatch, outcome):
    path = Path(__file__).parents[1] / 'scripts' / 'calibrate_yam_gripper.py'
    spec = importlib.util.spec_from_file_location('calibration_under_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    entered, stop_requested, finished = (threading.Event() for _ in range(3))
    events = []

    class Chain:
        running = True
        motor_offset = [0.0] * 7

        def exchange(self):
            entered.set()
            assert stop_requested.wait(2)
            events.append('last_can_send')
            finished.set()

    chain = Chain()

    def socket_close():
        assert finished.is_set(), 'Socket closed while CAN exchange was still in flight'
        events.append('socket_close')

    chain.motor_interface = SimpleNamespace(close=socket_close)

    def close():
        events.append('robot_loop_stopped')
        chain.running = False
        stop_requested.set()
        chain.motor_interface.close()

    robot = SimpleNamespace(motor_chain=chain, close=close,
        get_robot_info=lambda: {'gripper_limits': [1.0, 1.0] if outcome == 'invalid_limits' else [6.4, 1.2]})
    worker = threading.Thread(target=chain.exchange)

    def factory(**kwargs):
        assert kwargs['channel'] == 'fake_can' and kwargs['zero_gravity_mode'] is False
        worker.start()
        assert entered.wait(2)
        return robot

    monkeypatch.setitem(sys.modules, 'i2rt.robots.get_robot', SimpleNamespace(get_yam_robot=factory))
    monkeypatch.setitem(sys.modules, 'i2rt.robots.utils',
                        SimpleNamespace(GripperType=SimpleNamespace(LINEAR_4310=object())))
    replies = iter(['CALIBRATE', 'SAVE' if outcome == 'save' else 'NO', ''])
    monkeypatch.setattr('builtins.input', lambda _: next(replies))
    destination = tmp_path / 'left.yaml'
    try:
        args = ['--side', 'left', '--channel', 'fake_can', '--output', str(destination)]
        if outcome == 'invalid_limits':
            with pytest.raises(ValueError, match='invalid gripper limits'):
                module.main(args)
        else:
            assert module.main(args) == (0 if outcome == 'save' else 1)
        assert not worker.is_alive()
        assert events == ['robot_loop_stopped', 'last_can_send', 'socket_close']
        assert chain.motor_interface.close is socket_close
        assert destination.exists() == (outcome == 'save')
        if destination.exists():
            assert yaml.safe_load(destination.read_text()) == {'adapter_config': {
                'left_gripper_limits': [6.4, 1.2], 'left_gripper_calibration_offset': 0.0}}
    finally:
        stop_requested.set()
        if worker.ident is not None:
            worker.join(2)
