"""Platform identity and local YAM contract; no hardware or network access."""
import asyncio
from dataclasses import replace

import pytest

from colosseum_client import adapters, local_policy
from colosseum_client.local_policy import LocalPolicyClient
from colosseum_client.local_protocol import decode_control, encode_control
from colosseum_client.robot_config import RobotClientConfig
from colosseum_client.robots import yam, yam_eef


def config(**kwargs):
    return RobotClientConfig(url='ws://router', token='test-only-token',
        robot_type='yam2', cameras={}, control_hz=30,
        policy_server_url='ws://127.0.0.1:8000', **kwargs)


def test_exact_alias_resolves_yam_without_opening_hardware(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Hardware must not open')
    monkeypatch.setattr(yam, '_open_arm', forbidden)
    assert adapters.load_adapter_factory('yam2') is yam.YAMRobot
    assert adapters.load_adapter_factory('yam') is yam.YAMRobot
    monkeypatch.setattr(adapters, 'entry_points', lambda **kwargs: [])
    with pytest.raises(ValueError, match='not installed'):
        adapters.load_adapter_factory('yam20')


def test_joint_factory_preserves_identity_and_strips_eef_only_options(monkeypatch):
    settings = {'left_channel': 'test-only', 'inspect_eef': {'eef_low': []}}
    cfg = config(adapter_config=settings)
    seen = []
    monkeypatch.setattr(adapters, 'load_adapter_factory',
                        lambda name: lambda value: seen.append((name, value)))
    adapters.make_robot(cfg)
    assert seen[0][0] == seen[0][1].robot_type == cfg.robot_type == 'yam2'
    assert seen[0][1].adapter_config == {'left_channel': 'test-only'}
    assert cfg.adapter_config == settings


def test_eef_routes_alias_but_retains_calibration_and_frequency_checks(monkeypatch):
    cfg = config()
    with pytest.raises(ValueError, match='calibrated'):
        yam_eef.YAMEEFRobot(cfg)
    with pytest.raises(ValueError, match='control_hz: 30'):
        yam_eef.YAMEEFRobot(replace(cfg, control_hz=15))
    seen = []
    monkeypatch.setattr(yam_eef, 'YAMEEFRobot', lambda value: seen.append(value))
    adapters.make_robot(cfg, action_space='eef_abs_pose')
    assert seen == [cfg]


@pytest.mark.asyncio
async def test_router_identity_yam2_local_policy_yam_and_no_credential_forwarding(monkeypatch):
    cfg = config()
    c = LocalPolicyClient(cfg, 'http://router', robot_type=cfg.robot_type,
        joint_count=12, control_hz=30, action_spaces={'joint_position': 14, 'eef_abs_pose': 14})
    model = dict(url='https://huggingface.co/example/model', revision='a' * 40,
        subfolder='', action_space='joint_position', action_dim=14, control_hz=30, max_horizon=1)
    preparation = dict(type='prepare', protocol_version=1, run_id='alias-test',
        preparation_id='p', model=model, test=False,
        task={'instruction': 'synthetic test', 'robot_id': 'yam2'})
    sent = []

    class Router:
        first = True
        async def recv(self):
            if self.first:
                self.first = False
                return encode_control(preparation)
            await asyncio.Event().wait()
        async def send(self, raw):
            pass

    class Policy:
        async def recv(self):
            return encode_control({**preparation, 'type': 'ready', 'verification_only': False})
        async def send(self, raw):
            message = decode_control(raw)
            sent.append(message)
            assert message['robot_type'] == 'yam'
            assert message['task']['robot_id'] == 'yam2'
            assert cfg.token not in str(message)
        def __aiter__(self):
            return self
        async def __anext__(self):
            await asyncio.Event().wait()

    router, policy = Router(), Policy()
    async def connect(url, **kwargs):
        if url == cfg.policy_server_url:
            assert 'additional_headers' not in kwargs
            return policy
        assert url == 'ws://router/api/eval/runs/alias-test/local'
        assert kwargs['additional_headers']['Authorization'] == 'Bearer ' + cfg.token
        return router
    monkeypatch.setattr(local_policy, 'connect', connect)
    try:
        await asyncio.wait_for(c.connect(evaluation_run='alias-test'), 1)
        assert len(sent) == 1
        assert c.robot_spec.robot_type == cfg.robot_type == 'yam2'
        assert c.robot_spec.joint_count == 12
        assert 'robot_type' not in preparation
        assert preparation['task']['robot_id'] == 'yam2'
    finally:
        pending = [task for task in (c.receiver_task, c.reporting_task, c.heartbeat_task) if task]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
