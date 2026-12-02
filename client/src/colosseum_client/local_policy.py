"""Local policy WS protocol: Protobuf control and inference frames."""
import asyncio
import contextlib
import inspect
import json
import hashlib
import struct
import math
import logging
import socket
import time
from urllib.parse import urlsplit, urlunsplit, quote

from websockets.asyncio.client import connect

from .local_protocol import encode_control, decode_control
from .robot_config import hardware_robot_type
from .timeouts import timeout
from .diagnostics import close_resources

from .client import ColosseumClient, ProtocolError
from . import colosseum_pb2 as pb


async def receive_control(connection, timeout=30):
    raw = await asyncio.wait_for(connection.recv(), timeout)
    value = decode_control(raw)
    if not isinstance(value, dict):
        raise ProtocolError('Local policy/control request failed: malformed response')
    if value.get('type') == 'error':
        code = str(value.get('code', 'LOCAL_POLICY_ERROR')).strip() or 'LOCAL_POLICY_ERROR'
        message = str(value.get('message', '')).strip()
        raise ProtocolError(f'Local policy/control request failed: {code}{": " + message if message else ""}')
    return value


async def capabilities(url):
    async with connect(url, proxy=None, open_timeout=10, max_size=65536) as connection:
        await connection.send(encode_control(dict(type='capabilities', protocol_version=1)))
        reply = await receive_control(connection)
        if reply.get('type') != 'capabilities' or reply.get('protocol_version') != 1:
            raise ProtocolError('Invalid local runtime capabilities')
        return reply


class LocalPolicyClient(ColosseumClient):
    def __init__(self, config, api_base, **kwargs):
        super().__init__(config.policy_server_url, '', '', **kwargs)
        parts = urlsplit(api_base)
        self.control_base = urlunsplit(('wss' if parts.scheme == 'https' else 'ws', parts.netloc,
                                       parts.path.rstrip('/'), '', ''))
        self.llm_api_keys = dict(getattr(config, "llm_api_keys", {}))
        self.llm_account_logins = dict(getattr(config, "llm_account_logins", {}))
        self.llm_control_mode = getattr(config, "llm_control_mode", "joint_pos")
        self.native_control_mode = "joint_pos"
        self.native_action_dim = None
        self.router_token = config.token
        self.institution = config.institution.strip()
        self.test_robot = config.test or config.robot_type == "test"
        self.hardware_robot_type = hardware_robot_type(config.robot_type)
        self.use_local_action_contract = config.use_local_action_contract
        self.inference_timeout = config.deadline_ms / 1000
        self.prepare_timeout = config.prepare_timeout
        self.policy_ping_interval = config.policy_ping_interval
        self.policy_ping_timeout = config.policy_ping_timeout
        self.control = None
        self.control_lock = asyncio.Lock()
        self.heartbeat_task = None
        self.failure = None
        self.failure_detail = None
        self.incoming = asyncio.Queue(maxsize=4)
        self.receiver_task = None
        self.reporting_task = None
        self.reports = asyncio.Queue(maxsize=1024)

    async def connect(self, *, evaluation_run='', verification_only=False, send_dummy=False, before_start=None, **kwargs):
        if send_dummy and not self.test_robot:
            raise ProtocolError("Synthetic inference requires robot_type: test")
        self.run_id = evaluation_run
        self.control = await connect(self.control_base + f'/api/eval/runs/{evaluation_run}/local',
            additional_headers={'Authorization': f'Bearer {self.router_token}', 'X-Colosseum-Institution': quote(self.institution,safe='')},
            proxy=None, open_timeout=10, max_size=65536,
            ping_interval=self.policy_ping_interval, ping_timeout=self.policy_ping_timeout)
        preparation = await receive_control(self.control)
        if preparation.get('type') != 'prepare' or preparation.get('run_id') != evaluation_run or preparation.get('protocol_version') != 1:
            raise ProtocolError('Invalid Router preparation')
        if not verification_only and bool(preparation.get('test', False)) != self.test_robot:
            raise ProtocolError('Router test flag differs from client configuration')
        self.router_model = preparation['model']
        self.model = self.router_model
        self.task = preparation['task']
        dimensions = {a.name: a.action_dim for a in self.robot_spec.action_spaces}
        llm_assigned = self.model.get('model_type') == 'llm'
        if (not verification_only and not self.test_robot and not self.use_local_action_contract
                and (dimensions.get(self.model['action_space']) != self.model['action_dim']
                     or (not llm_assigned and self.model['control_hz'] != self.robot_spec.control_hz))):
            raise ProtocolError('Assigned model does not support this robot action contract')
        simulate = False
        # Router credentials never travel to the local service.
        self.connection = await connect(self.router_url, proxy=None, open_timeout=10,
            compression=None, max_size=32 * 1024 * 1024,
            ping_interval=self.policy_ping_interval, ping_timeout=self.policy_ping_timeout)
        if send_dummy or simulate:
            preparation = {**preparation, "state":"simulate", "verification_only":True}
        from .llm_credentials import local_preparation
        await self.connection.send(encode_control(
            local_preparation({**preparation, 'robot_type': self.hardware_robot_type},
                              self.llm_api_keys, self.router_url,
                              account_logins=self.llm_account_logins,
                              use_local_action_contract=self.use_local_action_contract)))
        async with timeout(self.prepare_timeout):
            while True:
                ready = await receive_control(self.connection, self.prepare_timeout)
                if ready.get('run_id') != evaluation_run or ready.get('preparation_id') != preparation['preparation_id']:
                    raise ProtocolError('Local preparation correlation mismatch')
                if not verification_only and ready.get('type') == 'received':
                    simulate = ready.get('verification_only') is True
                    if simulate and not self.test_robot:
                        raise ProtocolError('Simulation server requires test: true')
                    if ready.get('model') != self.model:
                        raise ProtocolError('Invalid model receipt')
                    continue
                if ready.get('type') == 'progress':
                    state = ready.get('state')
                    if state not in {'downloading', 'loading', 'warming_up'}:
                        raise ProtocolError('Invalid preparation progress')
                    print(f"Policy: {state} {ready.get('message', '')}", flush=True)
                    continue
                if verification_only:
                    if (ready.get('type') != 'received' or ready.get('model') != self.model
                            or ready.get('verification_only') is not True or ready.get('loaded') is not False
                            or ready.get('transport') != urlsplit(self.router_url).scheme):
                        raise ProtocolError('Invalid WebSocket verification receipt')
                    break
                if ready.get('type') == 'simulation_ready' or ready.get('verification_only') is True:
                    if not self.test_robot:
                        raise ProtocolError('Simulation server requires test: true')
                if simulate and ready.get('type') == 'simulation_ready':
                    if ready.get('verification_only') is not True or ready.get('loaded') is not False:
                        raise ProtocolError('Invalid simulation readiness')
                    ready = {**ready, 'type':'ready', 'state':'simulation'}
                if ready.get('type') != 'ready' or ready.get('model') != self.router_model:
                    raise ProtocolError('Local model revision/profile mismatch')
                mode = ready.get('control_mode', 'joint_pos')
                internal_dim = ready.get('internal_action_dim', self.model['action_dim'])
                expected_mode = (self.llm_control_mode if self.model.get('model_type') == 'llm'
                                 else 'joint_pos')
                if mode == 'eef_abs_pose' and self.use_local_action_contract:
                    # YAM EE: the effective model in ready.message carries the action space.
                    expected_mode = mode
                expected_dim = (7 if expected_mode == 'eef_delta_pose' else self.model['action_dim'])
                if mode != expected_mode or internal_dim != expected_dim:
                    raise ProtocolError('Local control mode or internal action dimension differs from Client config')
                self.supports_recording_drain = False
                with contextlib.suppress(ValueError, TypeError):
                    extra_recording = json.loads(ready.get('message') or '{}')
                    self.supports_recording_drain = extra_recording.get('roboeval_evidence_v1') is True
                self.native_control_mode = mode
                self.native_action_dim = internal_dim
                if self.use_local_action_contract:
                    extra = {}
                    raw_message = ready.get('message')
                    if isinstance(raw_message, str) and raw_message.startswith('{'):
                        with contextlib.suppress(json.JSONDecodeError):
                            parsed = json.loads(raw_message)
                            if isinstance(parsed, dict):
                                extra = parsed
                    effective = extra.get('effective_model', ready.get('effective_model'))
                    if effective is None and self.router_model.get('model_type', 'vla') != 'llm':
                        effective = self.router_model
                    if (not isinstance(effective, dict)
                            or effective.get('url') != self.router_model.get('url')
                            or effective.get('revision') != self.router_model.get('revision')
                            or effective.get('subfolder', '') != self.router_model.get('subfolder', '')):
                        raise ProtocolError('Local effective model identity mismatch')
                    if (dimensions.get(effective.get('action_space')) != effective.get('action_dim')
                            or (effective.get('model_type') != 'llm'
                                and effective.get('control_hz') != self.robot_spec.control_hz)):
                        raise ProtocolError('Local effective model does not support this robot action contract')
                    self.model = effective
                break
        if verification_only:
            if send_dummy:
                ready['simulation'] = await self._simulate(preparation)
            return ready
        if before_start is not None:
            if inspect.iscoroutinefunction(before_start):
                approved = await before_start(self.model, self.task)
            else:
                approved = await asyncio.to_thread(before_start, self.model, self.task)
            if approved is not True:
                raise ProtocolError('Operator did not confirm the prepared local trial')
        self.session_id = evaluation_run
        self.receiver_task = asyncio.create_task(self._receive())
        # Readiness comes from Policy Server. Router acknowledgments are consumed
        # in order in the background, never on the inference/action start path.
        router_ready = {key: value for key, value in ready.items()
                        if key not in {'effective_model', 'local_contract_override', 'message'}}
        self.reporting_task = asyncio.create_task(self._report_lifecycle(router_ready))
        self.heartbeat_task = asyncio.create_task(self._heartbeat())
        return pb.SessionReady(policy_id='assigned-policy', action_spaces=[self.model['action_space']],
            control_hz=self.model['control_hz'], max_horizon=self.model['max_horizon'])

    async def _simulate(self, preparation):
        print(f'SIMULATION: preparing model (timeout {self.prepare_timeout}s)', flush=True)
        started = asyncio.get_running_loop().time()
        try:
            async with timeout(self.prepare_timeout):
                while True:
                    reply = await receive_control(self.connection, self.prepare_timeout)
                    if (reply.get('run_id') != self.run_id or
                            reply.get('preparation_id') != preparation['preparation_id'] or
                            reply.get('verification_only') is not True or reply.get('loaded') is not False):
                        raise ProtocolError('Invalid simulation preparation identity')
                    if reply.get('type') == 'simulation_ready' and reply.get('model') == self.model:
                        break
                    if reply.get('type') != 'progress' or reply.get('state') not in {'downloading','loading','warming_up'}:
                        raise ProtocolError('Expected simulation progress or readiness')
                    print(f"Policy: {reply['state']} — {reply.get('message','')} "
                          f"[elapsed {asyncio.get_running_loop().time()-started:.1f}s]", flush=True)
        except asyncio.TimeoutError as exc:
            raise ProtocolError(f'Model preparation timed out after {self.prepare_timeout}s') from exc
        print('SIMULATION ready; sending 3 dummy observations; returned actions will only be validated.', flush=True)
        results = []
        for sequence in range(1, 4):
            obs = pb.Observation(instruction=self.task['instruction'], control_step=sequence-1)
            for name, size in [('joint_position',7), ('gripper_position',1), ('cartesian_position',6)]:
                obs.state[name].CopyFrom(pb.Tensor(shape=[size], dtype=pb.FLOAT32,
                    data=struct.pack(f'<{size}f', *([0.0]*size))))
            obs.sensors.add(sensor_id='head_image', encoding=pb.RAW_RGB, width=32, height=24,
                            data=bytes([32,128,224])*(32*24))
            frame = self._frame(pb.OBSERVATION, obs, session_id=self.run_id, sequence=sequence)
            frame.deadline_ms = int(self.inference_timeout * 1000)
            started = asyncio.get_running_loop().time()
            print(f'Inference {sequence}/3: waiting (timeout {self.inference_timeout:g}s)...', flush=True)
            try:
                async with timeout(self.inference_timeout):
                    await self.connection.send(frame.SerializeToString())
                    raw = await self.connection.recv()
            except asyncio.TimeoutError as exc:
                raise ProtocolError(f'Inference {sequence} timed out after {self.inference_timeout:g}s') from exc
            if not isinstance(raw, bytes):
                raise ProtocolError('Expected binary synthetic ActionPlan')
            reply = pb.RelayFrame.FromString(raw)
            if reply.type == pb.LOCAL_CONTROL:
                error = decode_control(raw)
                raise ProtocolError(f"Simulation failed: {error.get('code')} {error.get('message','')}")
            if reply.protocol_version != 1 or reply.type != pb.ACTION_PLAN or reply.session_id != self.run_id:
                raise ProtocolError('Invalid synthetic ActionPlan frame')
            plan = pb.ActionPlan.FromString(reply.payload)
            if (reply.sequence != sequence or plan.request_sequence != sequence or plan.plan_id != sequence
                    or plan.start_step != sequence-1 or plan.valid_until_step != sequence-1
                    or plan.control_hz != self.model['control_hz']
                    or list(plan.actions.shape) != [1, self.model['action_dim']]
                    or plan.actions.dtype != pb.FLOAT32 or len(plan.actions.data) != self.model['action_dim']*4
                    or any(not math.isfinite(x[0]) for x in struct.iter_unpack('<f',plan.actions.data))):
                raise ProtocolError('Invalid synthetic ActionPlan contract')
            elapsed = asyncio.get_running_loop().time()-started
            results.append(dict(sequence=sequence, elapsed_seconds=round(elapsed,3),
                action_shape=list(plan.actions.shape), data_sha256=hashlib.sha256(frame.payload).hexdigest()))
            print(f'Inference {sequence}/3: received fake action {list(plan.actions.shape)} in {elapsed:.2f}s', flush=True)
        await self.connection.send(pb.RelayFrame(protocol_version=1,type=pb.SESSION_CLOSE,
                                                session_id=self.run_id).SerializeToString())
        return dict(loaded=False, synthetic=True, inferences=results)

    def _diagnostic(self, event, **fields):
        print(json.dumps(dict(event=event, run_id=self.run_id,
                              timestamp=time.time(), **fields), ensure_ascii=False), flush=True)

    def _router_tcp_info(self):
        # Linux TCP_INFO prefix through tcpi_total_retrans. Diagnostic only;
        # unsupported transports/platforms must not affect trial execution.
        try:
            transport = getattr(self.control, 'transport', None)
            if transport is None:
                return None
            sock = transport.get_extra_info('socket')
            if sock is None or not hasattr(socket, 'TCP_INFO'):
                return None
            raw = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 104)
            values = struct.unpack('=8B24I', raw)
            return dict(state=values[0], unacked=values[12],
                        rtt_ms=round(values[23] / 1000, 3),
                        total_retrans=values[31])
        except (OSError, AttributeError, ValueError, struct.error):
            return None

    def _remember_failure(self, exc, stage, *, started=None, phase=None):
        # Secondary heartbeat/cleanup failures must not replace the original cause.
        if self.failure is not None:
            return
        self.failure = exc
        # Wake an inference already waiting for a plan. A full queue already
        # wakes the consumer; ensure_active rejects its cached plan.
        if not self.incoming.full():
            self.incoming.put_nowait(exc)
        elapsed = None if started is None else round(time.monotonic() - started, 3)
        self.failure_detail = dict(stage=stage, phase=phase,
                                   error_type=type(exc).__name__, message=str(exc),
                                   elapsed_s=elapsed)
        if stage.startswith('router_'):
            self.failure_detail['tcp'] = self._router_tcp_info()
        self._diagnostic('local_trial_failure', **self.failure_detail)
        logging.getLogger(__name__).error(
            'Local trial failure run=%s stage=%s phase=%s', self.run_id, stage, phase,
            exc_info=(type(exc), exc, exc.__traceback__))

    async def _receive(self):
        try:
            async for raw in self.connection:
                if isinstance(raw, str):
                    raise ProtocolError('Expected binary inference frame')
                frame = pb.RelayFrame.FromString(raw)
                if frame.protocol_version != 1 or frame.session_id != self.run_id:
                    raise ProtocolError('Invalid local inference frame')
                if frame.type == pb.ERROR:
                    error = pb.Error.FromString(frame.payload)
                    message = error.message.strip()
                    code = error.code.strip() or 'LOCAL_POLICY_ERROR'
                    raise ProtocolError(f'Local inference failed: {code}{": " + message if message else ""}')
                if frame.type == pb.LOCAL_CONTROL and getattr(self, '_recording_drain', None) is not None:
                    payload = json.loads(frame.payload)
                    future = self._recording_drain
                    if not future.done():
                        if 'recording_drain_error' in payload:
                            future.set_exception(ValueError('Terminal recording unavailable: ' + payload['recording_drain_error']))
                        elif 'recording_drain' in payload:
                            future.set_result(payload['recording_drain'])
                        else:
                            future.set_exception(ValueError('Invalid terminal recording reply'))
                    continue
                if frame.type != pb.ACTION_PLAN:
                    raise ProtocolError('Invalid local inference frame')
                self.incoming.put_nowait(frame)
            raise ProtocolError('Local policy disconnected')
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._remember_failure(exc, 'policy_receive')

    async def _expect(self, expected_type):
        self.ensure_active()
        frame = await self.incoming.get()
        if isinstance(frame, Exception):
            self.ensure_active()
            raise ProtocolError(f'{type(frame).__name__}: {frame}') from frame
        self.ensure_active()
        if frame.type != expected_type:
            raise ProtocolError('Unexpected local message')
        return frame

    def ensure_active(self):
        if self.failure is not None:
            detail = self.failure_detail or {}
            stage = detail.get('stage', 'unknown')
            phase = detail.get('phase') or 'unknown'
            elapsed = detail.get('elapsed_s')
            reason = str(self.failure).strip() or type(self.failure).__name__
            raise ProtocolError(
                f'Local Trial connection is not active: {stage}/{phase}; '
                f'{type(self.failure).__name__}: {reason}; elapsed_s={elapsed}'
            ) from self.failure
        if not self.session_id:
            raise ProtocolError('Local Trial connection is not active')

    async def _control(self, kind, expected, **fields):
        self.ensure_active()
        started = time.monotonic()
        phase = 'waiting_lock'
        self._diagnostic('router_report_start', stage=kind, ack_timeout_s=10, tcp=self._router_tcp_info())
        try:
            async with self.control_lock:
                phase = 'sending'
                await self.control.send(encode_control(dict(type=kind, run_id=self.run_id, **fields)))
                phase = 'waiting_ack'
                reply = await receive_control(self.control, timeout=10)
                if reply != dict(type=expected, run_id=self.run_id, **fields):
                    raise ProtocolError('Invalid Router lifecycle acknowledgment')
                self._diagnostic('router_report_ack', stage=kind, elapsed_s=round(time.monotonic()-started, 3), tcp=self._router_tcp_info())
        except Exception as exc:
            self._remember_failure(exc, 'router_' + kind, started=started, phase=phase)
            raise

    async def _report_lifecycle(self, ready):
        started_at = time.monotonic()
        phase = 'sending'
        self._diagnostic('router_report_start', stage='start', ack_timeout_s=10)
        try:
            async with timeout(10):
                await self.control.send(encode_control(ready))
                phase = 'waiting_ack'
                started = await receive_control(self.control, timeout=10)
                if started != dict(type='started', run_id=self.run_id):
                    raise ProtocolError('Router rejected local Trial start report')
            self._diagnostic('router_report_ack', stage='start', elapsed_s=round(time.monotonic()-started_at, 3))
            phase = 'reporting'
            while True:
                kind, expected, fields = await self.reports.get()
                await self._control(kind, expected, **fields)
                if kind == 'finish':
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._remember_failure(exc, 'router_start' if phase != 'reporting' else 'router_reporting',
                                   started=started_at, phase=phase)
            raise

    def _queue_report(self, kind, expected, **fields):
        self.ensure_active()
        try:
            self.reports.put_nowait((kind, expected, fields))
        except asyncio.QueueFull as exc:
            self._remember_failure(exc, 'router_report_queue')
            raise ProtocolError('Router reporting backlog exceeded limit') from exc

    async def _heartbeat(self):
        try:
            while True:
                await asyncio.sleep(10)
                self._queue_report('heartbeat', 'heartbeat')
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._remember_failure(exc, 'router_heartbeat_loop')

    async def before_action(self, step):
        # Router local mode permits omitted step reports. Keep failure checks
        # for cached actions while heartbeat and finish report lifecycle state.
        self.ensure_active()

    async def infer(self, observation, *, deadline_ms=1000):
        self.ensure_active()
        observation.instruction = self.task['instruction']
        plan = await super().infer(observation, deadline_ms=deadline_ms)
        if plan.control_hz != self.model['control_hz']:
            raise ProtocolError('Local policy action control rate mismatch')
        if not plan.actions.shape or plan.actions.shape[0] > self.model['max_horizon']:
            raise ProtocolError('Local policy action horizon exceeds the assigned limit')
        return plan

    async def drain_recording(self):
        if not getattr(self, 'supports_recording_drain', False):
            raise ValueError('Policy does not support terminal recording evidence')
        self._recording_drain = asyncio.get_running_loop().create_future()
        await self.connection.send(pb.RelayFrame(protocol_version=1, type=pb.LOCAL_CONTROL,
            session_id=self.run_id, payload=b'roboeval_drain_v1').SerializeToString())
        return await asyncio.wait_for(asyncio.shield(self._recording_drain), timeout=30)

    async def finish(self):
        if self.heartbeat_task:
            self.heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.heartbeat_task
            self.heartbeat_task = None
        self._queue_report('finish', 'finished')
        # Before saving scores or starting B, confirm all A events were persisted.
        started = time.monotonic()
        try:
            async with timeout(30):
                await self.reporting_task
        except Exception as exc:
            self._remember_failure(exc, 'router_finish', started=started, phase='waiting_report_task')
            self.ensure_active()
            raise
        self.ensure_active()

    async def close(self):
        for task in (self.heartbeat_task, self.receiver_task, self.reporting_task):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        resources = [('Policy connection', super().close)]
        if self.control:
            resources.append(('Router control connection', self.control.close))
        await close_resources(resources)
