"""Offline installer for the 1.20 upload-cleaning patch; no database migrations."""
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


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def target_path(root, relative):
    relative = PurePosixPath(relative)
    if relative.is_absolute() or '..' in relative.parts or ':' in str(relative) or '\\' in str(relative):
        raise RuntimeError('补丁包含无效路径')
    path = Path(root).joinpath(*relative.parts)
    if Path(root).resolve() not in path.resolve().parents:
        raise RuntimeError('补丁路径越过项目目录')
    return path


def stopped(project):
    marker = project / 'logs' / 'server-process.json'
    if not marker.is_file() or os.name != 'nt':
        return
    pid = read(marker).get('process_id')
    if not pid:
        return
    import ctypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x1000, False, int(pid))
    if handle:
        try:
            code = ctypes.c_ulong()
            if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259:
                raise RuntimeError('请先停止原平台服务，再安装或回退数据上传补丁')
        finally:
            kernel.CloseHandle(handle)


def restore(project, backup):
    project, backup = Path(project).resolve(), Path(backup).resolve()
    if (project / 'logs' / 'data-upload-patch-backups') not in backup.parents:
        raise RuntimeError('回退目录不属于当前项目')
    manifest = read(backup / 'manifest.json')
    if manifest['project'] != str(project):
        raise RuntimeError('备份属于另一个项目')
    for item in manifest['files']:
        target = target_path(project, item['path'])
        saved = target_path(backup, item['path'])
        if target.is_dir() or item['existed'] and not saved.is_file():
            raise RuntimeError('备份不完整或目标不正确，未执行回退')
    for item in reversed(manifest['files']):
        target = target_path(project, item['path'])
        if item['existed']:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target_path(backup, item['path']), target)
        elif target.exists():
            target.unlink()


def install(project, payload, manifest, verify=None):
    project, payload = Path(project).resolve(), Path(payload).resolve()
    for item in manifest['files']:
        source, target = target_path(payload, item['path']), target_path(project, item['path'])
        if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != item['sha256']:
            raise RuntimeError('补丁文件校验失败：'+item['path'])
        if target.is_dir():
            raise RuntimeError('目标文件路径变成目录：'+item['path'])
    backup = project / 'logs' / 'data-upload-patch-backups' / dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup.mkdir(parents=True)
    records = {'project': str(project), 'patch': manifest['patch'], 'files': []}
    for item in manifest['files']:
        target = target_path(project, item['path'])
        records['files'].append({'path': item['path'], 'existed': target.exists()})
        if target.exists():
            saved = target_path(backup, item['path'])
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, saved)
    (backup / 'manifest.json').write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    try:
        for item in manifest['files']:
            target = target_path(project, item['path'])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target_path(payload, item['path']), target)
        if verify:
            verify()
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
    if not (project / 'manage.py').is_file():
        raise RuntimeError('请选择含 manage.py 的原项目根目录')
    stopped(project)
    if args.rollback:
        restore(project, args.rollback)
        print('上传补丁程序已回退；已导入数据和原始文件仍保留。')
        return 0
    python = project / 'runtime' / 'python310' / 'python.exe'
    if not python.is_file():
        python = project / '.venv' / 'Scripts' / 'python.exe'
    if not python.is_file():
        raise RuntimeError('找不到项目 Python，请检查项目是否完整解压')
    package = Path(__file__).resolve().parent
    env = os.environ.copy()
    env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')

    def verify():
        result = subprocess.run([str(python), 'manage.py', 'check'], cwd=project, env=env,
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=90)
        log = project / 'logs' / 'data-upload-patch-check.log'
        log.write_text(result.stdout+'\n'+result.stderr, encoding='utf-8')
        if result.returncode:
            raise RuntimeError('系统检查未通过，程序已回退。请查看 logs/data-upload-patch-check.log')

    backup = install(project, package / 'payload', read(package / 'payload_manifest.json'), verify)
    print('数据上传补丁安装成功。无需联网或重新构建前端。', flush=True)
    print('备份目录：'+str(backup), flush=True)
    print('请重启平台，Ctrl+F5 刷新，在数据管理选择文件夹后直接导入。', flush=True)
    return 0


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    try:
        raise SystemExit(main())
    except Exception as exc:
        print('补丁安装未完成：'+str(exc), flush=True)
        raise SystemExit(1)
