"""Narrow local review permissions and verified failure preservation for trial UI."""
import hashlib
import json
from pathlib import Path
import re
import shutil


def digest(path):
    value=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):value.update(block)
    return value.hexdigest()


def request_allowed(method, path, body=None):
    if method == 'GET':
        return True
    if method != 'POST':
        return False
    if path in {'/api/eval/start','/api/eval/reply','/api/eval/finish','/api/eval/reset'}:
        return True
    return bool(re.fullmatch(r'/api/evals/[A-Za-z0-9_-]+',path)
                and isinstance(body,dict) and body.get('action') in {'restart','save'})


def preserve_then_cleanup(cleanup, root, eid, store):
    root=Path(root).resolve()
    if not isinstance(eid,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',eid):
        raise ValueError('Invalid evaluation ID')
    folder=root/eid
    if folder.is_symlink() or folder.resolve().parent!=root:
        raise ValueError('Linked evaluation cannot be archived')
    document=json.loads((folder/'manifest.json').read_text())
    if document.get('error_recovery',{}).get('cleanup_complete'):
        return cleanup(root,eid,store)
    files={}
    for path in folder.rglob('*'):
        if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
            raise ValueError('Linked capture cannot be archived')
        if path.is_file():files[path.relative_to(folder).as_posix()]=digest(path)
    archive=root.parent/'failed-recordings'/eid
    if archive.is_symlink() or archive.parent.is_symlink():
        raise ValueError('Linked archive directory')
    if not archive.exists():
        archive.parent.mkdir(parents=True,exist_ok=True)
        shutil.copytree(folder,archive)
    for name,expected in files.items():
        copy=archive/name
        if not copy.is_file() or copy.is_symlink() or digest(copy)!=expected:
            raise ValueError('Archive verification failed; original retained: '+name)
    receipt=archive.with_suffix('.sha256.json')
    receipt.write_text(json.dumps(dict(source=str(folder),archive=str(archive),files=files),indent=2)+'\n')
    return cleanup(root,eid,store)
