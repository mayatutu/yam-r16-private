"""Scheduled A/B upload; server completion responses are durable receipts."""
import argparse
import fcntl
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from colosseum_client.evaluation import EvalAPI, save
from colosseum_client.robot_config import RobotClientConfig

BASE = Path('/home/ai/colosseum-client')
STATE = BASE / 'local/auto-upload'
LOG = logging.getLogger('auto-upload')


def inventory(root):
    result = []
    for p in sorted(root.rglob('*')):
        if p.is_file():
            h = hashlib.sha256()
            with p.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    h.update(block)
            result.append({'path': p.relative_to(root).as_posix(), 'size': p.stat().st_size,
                           'sha256': h.hexdigest()})
    return result


def validate(manifest, config):
    runs = manifest['assignment']['runs']
    if len(runs) != 2 or {r['side'] for r in runs} != {'A', 'B'} or len({r['id'] for r in runs}) != 2:
        raise ValueError('Expected distinct policy A/B runs')
    return runs


def dataset_for(folder, run, config):
    run_id = run['id']
    if Path(run_id).name != run_id or run_id in {'.', '..'}:
        raise ValueError('Unsafe run ID')
    run_dir = folder / run_id
    if json.loads((run_dir / 'recording-status.json').read_text()).get('complete') is not True:
        raise ValueError('Recording incomplete: ' + run_id)
    from colosseum_client.dataset_paths import exported_dataset
    manifest = json.loads((folder / 'manifest.json').read_text())
    root = exported_dataset(run_dir, manifest.get('dataset_exports', {}).get(run_id))
    info = json.loads((root / 'meta/info.json').read_text())
    cameras = {k for k, v in info['features'].items() if v.get('dtype') == 'video'}
    expected = {'observation.images.' + k for k in config.cameras}
    if not expected.issubset(cameras) or not cameras:
        raise ValueError('Missing camera features: ' + run_id)
    for camera in cameras:
        if not list((root / 'videos' / camera).rglob('*.mp4')):
            raise ValueError('Missing camera video: ' + camera)
    if not list((root / 'data').rglob('*.parquet')) or not list((root / 'meta').rglob('*.parquet')):
        raise ValueError('Missing data/metadata parquet: ' + run_id)
    from colosseum_client.roboeval_export import validate_uploaded_extension
    validate_uploaded_extension(root)
    files = inventory(root)
    if any(f['size'] == 0 for f in files):
        raise ValueError('Empty dataset file: ' + run_id)
    return root, files


class ReceiptAPI(EvalAPI):
    def request(self, method, path, body=None):
        response = super().request(method, path, body)
        if method == 'POST' and path.endswith('/dataset/complete'):
            if not isinstance(response, dict) or response.get('complete') is not True:
                raise RuntimeError('Server rejected dataset completion')
            self.completion = {'endpoint': path, 'response': response,
                               'received_at': datetime.now(timezone.utc).isoformat()}
        return response


def process(path, config, check=False):
    manifest = json.loads(path.read_text())
    runs = validate(manifest, config)
    if not check:
        from colosseum_client.dataset_guard import ensure_expanded_export, dataset_lock
        for run in runs:
            target = path.parent / run['id'] / 'lerobot'
            with dataset_lock(target):
                ensure_expanded_export(config, run['id'], target)
    # Validate BOTH sides before transferring either one.
    datasets = [(r, *dataset_for(path.parent, r, config)) for r in runs]
    receipt_path = STATE / 'receipts' / (path.parent.name + '.json')
    receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else {'runs': {}}
    identity = {'api_url': config.api_url, 'institution': config.institution}
    if receipt.get('destination') != identity:
        receipt = {'runs': {}, 'destination': identity}
    if check:
        LOG.info('READY %s: %s files', path.parent.name, sum(len(f) for _, _, f in datasets))
        return
    api = ReceiptAPI(config)
    try:
        remote = api.request('GET', '/assignments/' + path.parent.name)
        if {(r['id'], r['side']) for r in remote['runs']} != {(r['id'], r['side']) for r in runs}:
            raise ValueError('Server/local A/B assignment mismatch')
        for run, root, files in datasets:
            old = receipt['runs'].get(run['id'], {})
            if old.get('files') == files and old.get('server_completion'):
                continue
            api.completion = None
            api.upload_dataset(run['id'], root)
            if api.completion is None:
                raise RuntimeError('Missing server completion receipt')
            if inventory(root) != files:
                raise RuntimeError('Dataset changed during upload')
            receipt['runs'][run['id']] = {'side': run['side'], 'files': files,
                                         'server_completion': api.completion}
            receipt['success'] = False
            save(receipt_path, receipt)
        receipt['success'] = True
        receipt['evaluation_id'] = path.parent.name
        receipt['verified_at'] = datetime.now(timezone.utc).isoformat()
        save(receipt_path, receipt)
        LOG.info('SUCCESS %s: both policies have server receipts', path.parent.name)
    finally:
        api.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true', help='Local validation only; no upload')
    args = parser.parse_args()
    STATE.mkdir(parents=True, exist_ok=True)
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
                        handlers=[logging.StreamHandler(), logging.FileHandler(STATE / 'upload.log')])
    with (STATE / 'upload.lock').open('w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.info('Another upload is running; skipped overlapping trigger')
            return 0
        config = RobotClientConfig.from_yaml(str(BASE / 'configs/robot.yam-joint-llm.yaml'))
        root = Path(config.evaluation_dir).resolve()
        pending = []
        for path in sorted(root.glob('*/manifest.json')):
            if json.loads(path.read_text()).get('submitted') is True:
                pending.append(path)
        LOG.info('Found %d submitted evaluations; incomplete/unsubmitted evaluations excluded', len(pending))
        for attempt in range(1 if args.check else 7):
            failed = []
            for path in pending:
                try:
                    process(path, config, args.check)
                except Exception as exc:
                    LOG.error('FAILED %s attempt=%d error=%s', path.parent.name, attempt + 1, type(exc).__name__)
                    failed.append(path)
            pending = failed
            save(STATE / 'last-status.json', {'checked_at': datetime.now(timezone.utc).isoformat(),
                 'check_only': args.check, 'attempt': attempt + 1, 'failed': [p.parent.name for p in pending]})
            if not pending:
                return 0
            if attempt < 6 and not args.check:
                LOG.warning('Retrying %d failed evaluations in 300 seconds', len(pending))
                time.sleep(300)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
