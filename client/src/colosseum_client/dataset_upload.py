from .dataset_paths import exported_dataset
"""Backfill datasets for owned, finished evaluations without executing a robot."""
import argparse
from datetime import date, datetime, timedelta, timezone
import sqlite3
import json
from pathlib import Path
import re

from .evaluation import EvalAPI, save, export_expanded_run, expanded_recording
from .robot_config import RobotClientConfig


BEIJING = timezone(timedelta(hours=8))


def completed_date(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise argparse.ArgumentTypeError("Use YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Invalid calendar date") from exc


def preview_date(root, db_path, selected_date, evaluation_id=None):
    """Select confirmed submissions using a read-only UI database, without API calls."""
    with sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True) as db:
        rows = db.execute("SELECT id, confirmed_at FROM evaluations WHERE state='submitted' AND closed=1 ORDER BY id").fetchall()
    selected = []
    total_bytes = total_videos = total_datasets = 0
    for eval_id, confirmed_at in rows:
        if evaluation_id and eval_id != evaluation_id:
            continue
        try:
            timestamp = datetime.fromisoformat(confirmed_at.replace("Z", "+00:00"))
            if timestamp.utcoffset() is None:
                raise ValueError("missing timezone")
        except (AttributeError, TypeError, ValueError):
            print(f"Skip {eval_id}: missing or invalid confirmation time")
            continue
        if timestamp.astimezone(BEIJING).date() != selected_date:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_-]+", eval_id):
            print("Skip invalid evaluation ID")
            continue
        manifest = root / eval_id / "manifest.json"
        try:
            local = json.loads(manifest.read_text())
            runs = local["assignment"]["runs"]
            if local.get("submitted") is not True or len(runs) != 2 or {r["side"] for r in runs} != {"A", "B"}:
                raise ValueError("not a submitted A/B pair")
            ids = [r["id"] for r in runs]
            if len(set(ids)) != 2 or any(not re.fullmatch(r"[A-Za-z0-9_-]+", r) for r in ids):
                raise ValueError("invalid run IDs")
            pending = []
            for run_id in ids:
                run_dir = manifest.parent / run_id
                dataset = exported_dataset(run_dir, local.get('dataset_exports', {}).get(run_id))
                status = json.loads((run_dir / "recording-status.json").read_text())
                context_file = run_dir / 'recording-context.json'
                needs_export = (context_file.exists() and json.loads(context_file.read_text()).get('roboeval_required')
                                and not (dataset / 'meta/info.json').exists())
                if needs_export:
                    from .roboeval_export import source_extension
                    if status.get('complete') is not True or not local.get('result') or source_extension(run_dir) is None:
                        raise ValueError('Incomplete expanded source recording')
                    if local.get('datasets_uploaded', {}).get(run_id):
                        raise ValueError('Previously uploaded dataset is missing locally')
                    print(f'{eval_id}/{run_id}: will rebuild before upload; transfer size is unknown until export')
                    pending.append((run_id, dataset, 0, 0))
                    continue
                info = json.loads((dataset / "meta/info.json").read_text())
                videos = list(dataset.rglob("*.mp4"))
                if status.get("complete") is not True or not info or not videos or not list(dataset.rglob("*.parquet")):
                    raise ValueError("incomplete A/B recording or dataset")
                if not local.get("datasets_uploaded", {}).get(run_id):
                    files = [f for f in dataset.rglob("*") if f.is_file()]
                    size = sum(f.stat().st_size for f in files)
                    pending.append((run_id, dataset, len(videos), size))
            if not pending:
                print(f"Skip {eval_id}: already uploaded")
                continue
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"Skip {eval_id}: incomplete or unreadable local data ({type(exc).__name__})")
            continue
        selected.append((manifest, ids, pending))
        size = sum(r[3] for r in pending)
        videos = sum(r[2] for r in pending)
        total_bytes += size
        total_videos += videos
        total_datasets += len(pending)
        print(f"{eval_id}: {len(pending)} datasets, {videos} videos, {size} bytes")
    print(f"Beijing completion date: {selected_date}; {len(selected)} evaluations, "
          f"{total_datasets} datasets, {total_videos} videos, {total_bytes} bytes ({total_bytes / 1024**3:.3f} GiB)")
    return selected


def upload_date(config, selected, list_only=False):
    if list_only or not selected:
        return
    try:
        answer = input("Type upload to upload exactly the pending datasets listed above: ")
    except (EOFError, KeyboardInterrupt):
        print("Cancelled; nothing uploaded.")
        return
    if answer.strip() != "upload":
        print("Cancelled; nothing uploaded.")
        return
    api = EvalAPI(config)
    count = 0
    try:
        for manifest, ids, pending in selected:
            assignment = api.request("GET", f"/assignments/{manifest.parent.name}")
            if {r["id"] for r in assignment["runs"]} != set(ids):
                raise ValueError(f"Assignment run IDs changed: {manifest.parent.name}")
            for run_id, dataset, _, _ in pending:
                api.upload_dataset(run_id, dataset)
                local = json.loads(manifest.read_text())
                local.setdefault("datasets_uploaded", {})[run_id] = True
                save(manifest, local)
                count += 1
        print(f"Uploaded and verified {count} LeRobot datasets.")
    finally:
        api.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config")
    parser.add_argument("--evaluation-id", help="Upload one evaluation; defaults to all local datasets")
    parser.add_argument("--completed-on", type=completed_date, help="Upload submissions confirmed on YYYY-MM-DD (Beijing time); preview and confirmation required")
    parser.add_argument("--completion-db", type=Path, default=Path.home() / "colosseum-unified-ui-yam2/data/yam2.sqlite3", help="UI SQLite database for completion dates (opened read-only)")
    parser.add_argument("--list-only", action="store_true", help="Preview --completed-on selection without network access or uploads")
    args = parser.parse_args()
    if args.list_only and not args.completed_on:
        parser.error("--list-only requires --completed-on")
    if args.evaluation_id and not re.fullmatch(r"[A-Za-z0-9_-]+", args.evaluation_id):
        parser.error("Invalid evaluation ID")
    config = RobotClientConfig.from_yaml(args.config)
    root = Path(config.evaluation_dir).resolve()
    if args.completed_on:
        try:
            selected = preview_date(root, args.completion_db, args.completed_on, args.evaluation_id)
        except (OSError, sqlite3.Error) as exc:
            parser.error(f"Cannot read completion database: {exc}")
        upload_date(config, selected, args.list_only)
        return
    manifests = ([root / args.evaluation_id / "manifest.json"] if args.evaluation_id
                 else sorted(root.glob("*/manifest.json")))
    api = EvalAPI(config)
    count = 0
    try:
        for manifest in manifests:
            local = json.loads(manifest.read_text())
            paths = list(manifest.parent.glob("*/lerobot/meta/info.json"))
            expanded = expanded_recording(manifest.parent, local['assignment'])
            if not paths and not expanded:
                continue
            assignment = api.request("GET", f"/assignments/{manifest.parent.name}")
            for run in assignment["runs"]:
                dataset = exported_dataset(manifest.parent / run['id'], local.get('dataset_exports', {}).get(run['id']))
                if expanded:
                    if not local.get('submitted') or not local.get('result'):
                        raise ValueError('Expanded backfill requires confirmed final result')
                    dataset = export_expanded_run(config, local['assignment'], run, manifest.parent, local['result'])
                if not dataset.is_dir():
                    continue
                api.upload_dataset(run["id"], dataset)
                local.setdefault("datasets_uploaded", {})[run["id"]] = True
                save(manifest, local)
                count += 1
        print(f"Uploaded and verified {count} LeRobot datasets.")
    finally:
        api.close()


if __name__ == "__main__":
    main()
