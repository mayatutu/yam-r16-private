import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def uploader(monkeypatch):
    if sys.platform == 'win32':
        monkeypatch.setitem(sys.modules, 'fcntl', SimpleNamespace())
    path = Path(__file__).parents[1] / 'scripts/auto_upload.py'
    spec = importlib.util.spec_from_file_location('site_auto_upload', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture_run(tmp_path):
    run = tmp_path / 'run_a'
    run.mkdir()
    (run / 'recording-status.json').write_text('{"complete": true}')
    (tmp_path / 'manifest.json').write_text('{}')
    (run / 'lerobot').mkdir()
    root = run / 'export_physical_30hz/lerobot'
    (root / 'meta').mkdir(parents=True)
    (root / 'meta/colosseum.json').write_text(json.dumps({'delivery_profile': 'yam-30hz-physical-v1'}))
    (root / 'meta/info.json').write_text(json.dumps({'features': {'observation.images.front': {'dtype': 'video'}}}))
    for relative in ['data/a.parquet', 'meta/a.parquet', 'videos/observation.images.front/a.mp4']:
        p = root / relative
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'fixture')
    return root


def test_scheduled_upload_selects_physical_export(tmp_path, monkeypatch):
    module = uploader(monkeypatch)
    root = fixture_run(tmp_path)
    from colosseum_client import roboeval_export
    checked = []
    monkeypatch.setattr(roboeval_export, 'validate_uploaded_extension', checked.append)
    selected, files = module.dataset_for(tmp_path, {'id': 'run_a'}, SimpleNamespace(cameras=['front']))
    assert selected == root and checked == [root] and files


def test_scheduled_upload_rejects_failed_latest_export(tmp_path, monkeypatch):
    module = uploader(monkeypatch)
    fixture_run(tmp_path)
    (tmp_path / 'manifest.json').write_text(json.dumps({'dataset_exports': {'run_a': {'complete': False}}}))
    with pytest.raises(ValueError, match='refusing an older'):
        module.dataset_for(tmp_path, {'id': 'run_a'}, SimpleNamespace(cameras=['front']))


def test_guard_rejects_failed_export_before_network(tmp_path):
    from colosseum_client.dataset_guard import ensure_expanded_export
    root = fixture_run(tmp_path)
    run = root.parent.parent
    (run / 'recording-context.json').write_text('{"roboeval_required": true}')
    (tmp_path / 'manifest.json').write_text(json.dumps({'dataset_exports': {'run_a': {'complete': False}}}))
    with pytest.raises(ValueError, match='refusing an older'):
        ensure_expanded_export(None, 'run_a', run / 'lerobot')
