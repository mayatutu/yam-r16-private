"""30 Hz LeRobot plus a separate, verifiable 100 Hz aligned table."""
import json
import shutil
import tempfile
from pathlib import Path
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from .continuous_recording import align, command_coverage
from .roboeval_compact import load_stream
from .roboeval_export import digest, validate_uploaded_extension
from .dataset_guard import dataset_lock


def _raw_content(dataset):
    dataset = Path(dataset)
    marker = json.loads((dataset/'meta/colosseum.json').read_text())
    meta = marker['continuous_recording']
    if meta['version'] != 4:
        raise ValueError('100 Hz sidecar requires a dual-rate v4 export')
    states = load_stream(dataset, 'states', original=True).to_pylist()
    frames = load_stream(dataset, 'frames').to_pylist()
    actions = load_stream(dataset, 'actions', original=True).to_pylist()
    rows, columns, selected = align(states, frames, meta['policy_targets'], end=meta['end_monotonic_s'], cameras=marker['cameras'], grid_hz=100)
    coverage = command_coverage(meta['policy_targets'], columns, actions)
    arrays = {k: pa.array(v) for k,v in columns.items()}
    arrays.update(frame_index=pa.array(np.arange(len(rows),dtype=np.int64)),
                  timestamp=pa.array(np.arange(len(rows),dtype=np.float64)/100),
                  capture_monotonic_s=pa.array([r['captured_monotonic_s'] for r in rows]),
                  action=pa.array([r['action'] for r in rows],type=pa.list_(pa.float32(),14)),
                  **{'observation.state':pa.array([r['joints'][:6]+r['gripper'][:1]+r['joints'][6:]+r['gripper'][1:] for r in rows],type=pa.list_(pa.float32(),14))})
    for camera,sources in selected.items():
        prefix='observation.source_'+camera
        arrays[prefix+'_video_path']=pa.array(['../lerobot/'+f['video_path'] for f in sources])
        for key in ('video_stream_index','video_frame_index','video_timestamp_s'):
            arrays[prefix+'_'+key]=pa.array([f[key] for f in sources])
    table=pa.table(arrays)
    info=dict(schema_version=1,kind='aligned_table_not_native_sensor_stream',fps=100,rows=len(rows),
              assignment_id=marker.get('assignment_id'),run_id=marker.get('run_id'),
              start_monotonic_s=meta['start_monotonic_s'],end_monotonic_s=meta['end_monotonic_s'],
              source_resolution=meta['source_resolution'],source_video_fps=meta['source_video_fps'],
              lerobot='../lerobot',lerobot_marker_sha256=digest(dataset/'meta/colosseum.json'),
              source_dataset_sha256=marker['source_sha256'],command_coverage=coverage,
              state_action_order=marker['state_action_order'],state_action_units=marker['state_action_units'],
              action_semantics=meta['action_semantics'],initial_wait=meta['initial_wait'],
              columns={f.name:str(f.type) for f in table.schema})
    return table,info


def validate_raw_100hz(dataset, raw):
    dataset,raw=Path(dataset),Path(raw)
    validate_uploaded_extension(dataset)
    if {p.name for p in raw.iterdir()} != {'data.parquet','info.json'}:
        raise ValueError('100 Hz sidecar inventory differs')
    expected,info=_raw_content(dataset)
    saved=json.loads((raw/'info.json').read_text())
    checksum=saved.pop('data_sha256',None)
    if checksum!=digest(raw/'data.parquet') or saved!=info:
        raise ValueError('100 Hz sidecar metadata/checksum differs')
    if not pq.read_table(raw/'data.parquet').equals(expected,check_metadata=False):
        raise ValueError('100 Hz sidecar alignment differs')
    return dict(rows=expected.num_rows,fps=100,verified=True,command_coverage=info['command_coverage'])


def export_dual_rate(path, cameras, *, robot_type, task, metadata, output):
    from .lerobot_export import export_trial
    output=Path(output)
    with dataset_lock(output/'lerobot'):
        dataset=export_trial(path,cameras,fps=30,robot_type=robot_type,task=task,metadata=metadata,
                             continuous_training_fps=30,export_destination=output/'lerobot')
        raw=output/'raw_100hz'
        if not raw.exists():
            table,info=_raw_content(dataset)
            staging=Path(tempfile.mkdtemp(prefix='.raw-100hz-',dir=output))
            try:
                pq.write_table(table,staging/'data.parquet',compression='zstd')
                info['data_sha256']=digest(staging/'data.parquet')
                (staging/'info.json').write_text(json.dumps(info,indent=2,allow_nan=False)+'\n')
                validate_raw_100hz(dataset,staging)
                staging.rename(raw)
            finally:
                if staging.exists():shutil.rmtree(staging)
        validate_raw_100hz(dataset,raw)
        return dataset,raw
