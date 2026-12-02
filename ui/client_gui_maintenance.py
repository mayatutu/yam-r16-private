"""Reuse the installed official Eval Station as the YAM Policy supervisor.

Startup/status/shutdown never start or stop a service. Only explicit maintenance
requests use the official GUI's existing Policy endpoints; none opens a robot.
"""
import json
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, ProxyHandler, build_opener

from ui_diagnostics import tail


class ClientGUIMaintenance:
    def __init__(self, url, client_root, robot_type, institution):
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError('Invalid official Client GUI address')
        self.url = url.rstrip('/')
        self.ws_url = urlunsplit(('wss' if parts.scheme == 'https' else 'ws', parts.netloc,
                                 parts.path.rstrip('/') + '/ws', '', ''))
        self.client_root = Path(client_root)
        self.robot_type, self.institution = robot_type, institution
        self.http = build_opener(ProxyHandler({}))
        self.lock = threading.RLock()

    def request(self, route, post=False):
        request = Request(self.url + route, data=b'{}' if post else None,
                          headers={'Content-Type': 'application/json'})
        # No retries: a lost POST response does not mean the action was rejected.
        with self.http.open(request, timeout=8) as response:
            return json.load(response)

    def snapshot(self):
        from websockets.sync.client import connect
        with connect(self.ws_url, proxy=None, open_timeout=5, close_timeout=2, max_size=8 * 1024 * 1024) as ws:
            message = ws.recv(timeout=5)
        value = json.loads(message)
        if not isinstance(value, dict) or not isinstance(value.get('checks'), dict):
            raise ValueError('Invalid official Client GUI state')
        return value

    def verify_identity(self):
        config = self.request('/api/config')
        if config.get('robot') != self.robot_type or config.get('institution') != self.institution:
            raise ValueError('The official Client GUI belongs to a different robot or institution')

    def assert_idle(self):
        self.verify_identity()
        state = self.snapshot()
        if (state.get('recording') or state.get('preview') or state.get('prompt')
                or any(check.get('status') == 'running' for check in state['checks'].values())
                or state.get('run', {}).get('phase') not in ('idle', 'done', 'error')):
            raise ValueError('The original Client GUI is busy; finish its recording or preview first')
        return state

    def status(self):
        self.verify_identity()
        state = self.snapshot()
        check = state['checks'].get('server', {})
        return {'ok': check.get('status') == 'ok', 'status': check.get('status', 'idle'),
                'detail': check.get('detail') or 'Policy status unavailable', 'external': True}

    def set_policy(self, running):
        state = self.assert_idle()
        current = state['checks'].get('server', {}).get('status')
        if (running and current == 'ok') or (not running and current in ('idle', 'fail')):
            return {'ok': True, 'detail': 'Policy already running' if running else 'Policy already stopped', 'external': True}
        self.request('/api/check/' + ('server' if running else 'server_stop'), post=True)
        deadline = time.monotonic() + (130 if running else 40)
        while time.monotonic() < deadline:
            time.sleep(.25)
            check = self.snapshot()['checks'].get('server', {})
            status = check.get('status')
            if (running and status == 'ok') or (not running and status in ('idle', 'fail')):
                return {'ok': True, 'detail': check.get('detail', ''), 'external': True}
            if running and status == 'fail':
                return {'ok': False, 'detail': check.get('detail', 'Policy start failed'), 'external': True}
        raise TimeoutError('Policy operation is not confirmed; inspect the original Client GUI before retrying')

    def pids(self):
        # Protect the existing supervisor's descendants when displaying GPU use.
        roots, children = set(), {}
        script = str(self.client_root / 'scripts/eval_gui.py')
        for path in Path('/proc').glob('[0-9]*'):
            try:
                argv = (path / 'cmdline').read_bytes().decode(errors='replace').split('\0')
                pid = int(path.name)
                if script in argv:
                    roots.add(pid)
                parent = int((path / 'stat').read_text().rsplit(')', 1)[1].split()[1])
                children.setdefault(parent, []).append(pid)
            except (OSError, ValueError, IndexError):
                continue
        if not roots:
            raise ValueError('Cannot identify the Policy supervisor; GPU cleanup was not run')
        todo = list(roots)
        while todo:
            for pid in children.get(todo.pop(), []):
                if pid not in roots:
                    roots.add(pid)
                    todo.append(pid)
        return sorted(roots)

    def call(self, method, params=None):
        with self.lock:
            if method in ('startup', 'status'):
                return self.status()
            if method == 'pids':
                return self.pids()
            if method == 'logs':
                return {'POLICY_BUF': tail(self.client_root / 'local/logs/eval-gui-policy-server.log')}
            if method == 'start_policy':
                return self.set_policy(True)
            if method == 'stop_policy':
                return self.set_policy(False)
            if method == 'restart_policy':
                result = self.set_policy(False)
                return self.set_policy(True) if result['ok'] else result
            if method == 'shutdown':
                return {'ok': True, 'external': True}
            raise ValueError('Maintenance action unavailable on this workstation')

    def close(self):
        # The installed GUI owns Policy; closing this UI does not terminate it.
        return None
