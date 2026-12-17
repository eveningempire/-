"""Install or roll back the adjacent Engine-only payload without network access."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys


def within(path, parent):
    path, parent = Path(path).resolve(), Path(parent).resolve()
    return path != parent and parent in path.parents


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def target_path(project, relative):
    parts = PurePosixPath(relative)
    if parts.is_absolute() or '..' in parts.parts or '\\' in relative or ':' in relative:
        raise RuntimeError('补丁清单包含无效路径')
    path = Path(project).joinpath(*parts.parts)
    if not within(path, project):
        raise RuntimeError('补丁路径越过项目目录')
    return path


def restore(project, backup):
    project, backup = Path(project).resolve(), Path(backup).resolve()
    if not within(backup, project / 'logs' / 'engine-patch-backups'):
        raise RuntimeError('备份路径不属于当前项目')
    records = read(backup / 'manifest.json')
    if records['project'] != str(project):
        raise RuntimeError('备份属于另一个项目')
    for record in records['files']:
        path = target_path(project, record['path'])
        saved = target_path(backup, record['path'])
        if record['existed'] and not saved.is_file():
            raise RuntimeError('备份文件不完整，未执行回退')
        if path.is_dir():
            raise RuntimeError('补丁文件目标变成目录，未执行回退')
    for record in reversed(records['files']):
        path = target_path(project, record['path'])
        if record['existed']:
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target_path(backup, record['path']), path)
        elif path.exists():
            path.unlink()


def install(project, payload, manifest):
    project, payload = Path(project).resolve(), Path(payload).resolve()
    for record in manifest['files']:
        source = target_path(payload, record['path'])
        target = target_path(project, record['path'])
        if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != record['sha256']:
            raise RuntimeError('补丁文件损坏：' + record['path'])
        if target.is_dir():
            raise RuntimeError('目标文件路径是目录：' + record['path'])
    backup = project / 'logs' / 'engine-patch-backups' / dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup.mkdir(parents=True)
    records = {'project': str(project), 'patch': manifest['patch'], 'files': []}
    for record in manifest['files']:
        target = target_path(project, record['path'])
        records['files'].append({'path': record['path'], 'existed': target.exists()})
        if target.exists():
            saved = target_path(backup, record['path'])
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, saved)
    (backup / 'manifest.json').write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    try:
        for record in manifest['files']:
            target = target_path(project, record['path'])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target_path(payload, record['path']), target)
    except Exception:
        restore(project, backup)
        raise
    return backup


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', required=True)
    parser.add_argument('--rollback')
    args = parser.parse_args()
    project = Path(args.project).resolve()
    package = Path(__file__).resolve().parent
    if not (project / 'manage.py').is_file():
        raise RuntimeError('请指定含有 manage.py 的 1.20 项目根目录')
    # The repair payload has no Django dependency and can safely check the marker.
    sys.path.insert(0, str(package / 'payload'))
    from phm_engine_repair import ensure_platform_stopped
    ensure_platform_stopped(project)
    if args.rollback:
        restore(project, args.rollback)
        print('补丁程序文件已回退。Engine 安装本身请使用修复报告中的备份目录回退。')
        return 0
    manifest = read(package / 'payload_manifest.json')
    backup = install(project, package / 'payload', manifest)
    print('程序补丁已安装。备份目录：' + str(backup), flush=True)
    python = project / 'runtime' / 'python310' / 'python.exe'
    if not python.is_file():
        python = project / '.venv' / 'Scripts' / 'python.exe'
    if not python.is_file():
        raise RuntimeError('找不到项目 Python。补丁程序已安装，请检查是否完整解压 1.20。')
    result = subprocess.run([str(python), str(project / 'phm_engine_repair.py'), '--interactive', '--verify-startup'], cwd=project)
    if result.returncode:
        print('程序补丁已保留，Engine 检查未完全通过。请查看 logs/matlab-engine-repair-result.json。', flush=True)
    return result.returncode


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    try:
        raise SystemExit(main())
    except Exception as exc:
        print('安装未完成：' + str(exc), flush=True)
        raise SystemExit(1)
