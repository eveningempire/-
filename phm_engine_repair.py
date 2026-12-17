"""Transactional offline Engine repair; native binaries stay in local MATLAB."""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile
import traceback

HOOK = '_phm_matlab_engine_paths.py'
PTH = 'phm_matlab_engine_paths.pth'


class RepairError(RuntimeError):
    pass


def read_json(path):
    path = Path(path)
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.is_file() else {}


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def installation_root(value):
    path = Path(str(value).strip().strip('"').strip("'")).resolve()
    if path.name.lower() == 'matlab.exe':
        path = path.parent
    if path.name.lower() == 'bin':
        path = path.parent
    elif path.name.lower() == 'win64' and path.parent.name.lower() == 'bin':
        path = path.parent.parent
    if not (path / 'bin' / 'matlab.exe').is_file():
        raise RepairError(f'该目录没有 bin/matlab.exe：{path}')
    return path


def matlab_release(root):
    import re
    version = Path(root) / 'VersionInfo.xml'
    text = version.read_text(encoding='utf-8-sig', errors='replace') if version.is_file() else str(root)
    match = re.search(r'R\d{4}[ab]', text)
    if not match:
        raise RepairError('无法确认 MATLAB 版本，请检查安装目录的 VersionInfo.xml')
    return match.group()


def select_matlab(project, requested=None, interactive=False):
    override = os.environ.get('PHM_MATLAB_ROOT')
    if requested:
        root = installation_root(requested)
        if override and installation_root(override) != root:
            raise RepairError('PHM_MATLAB_ROOT 与所选目录不同；请先修改该环境变量。')
        return root
    if override:
        return installation_root(override)
    configured = read_json(Path(project) / 'config' / 'matlab_runtime.json').get('matlab_root')
    if configured:
        try:
            return installation_root(configured)
        except RepairError:
            print(f'忽略当前电脑不存在的旧配置：{configured}', flush=True)
    candidates = []
    executable = shutil.which('matlab.exe')
    if executable:
        candidates.append(str(Path(executable).parent.parent))
    if os.name == 'nt':
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, r'SOFTWARE\MathWorks\MATLAB', 0, winreg.KEY_READ | view) as key:
                        for index in range(winreg.QueryInfoKey(key)[0]):
                            try:
                                with winreg.OpenKey(key, winreg.EnumKey(key, index)) as sub:
                                    candidates.append(winreg.QueryValueEx(sub, 'MATLABROOT')[0])
                            except OSError:
                                pass
                except OSError:
                    pass
    found = {}
    for candidate in candidates:
        try:
            root = installation_root(candidate)
            found[str(root).casefold()] = root
        except RepairError:
            pass
    if len(found) == 1:
        return next(iter(found.values()))
    if interactive:
        print('请输入本机 MATLAB 根目录，例如 D:\\programfiles\\Matlab2025b', flush=True)
        return installation_root(input('MATLAB 目录：'))
    raise RepairError('请先在平台保存本机 MATLAB 目录，或用 --matlab-root 指定目录。')


def supported_python(package):
    """Read constants without executing vendor setup/import code."""
    for path in (Path(package) / 'engine' / '__init__.py', Path(package) / '__init__.py'):
        if not path.is_file():
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '_supported_versions' for t in node.targets):
                try:
                    return [str(item).replace('_', '.') for item in ast.literal_eval(node.value)]
                except (ValueError, TypeError):
                    pass
    raise RepairError('Engine 接口没有可验证的 Python 支持版本声明。')


def native_paths(root):
    root = Path(root)
    engine = root / 'extern' / 'engines' / 'python' / 'dist' / 'matlab' / 'engine' / 'win64'
    paths = [engine, root / 'extern' / 'bin' / 'win64', root / 'bin' / 'win64']
    if not paths[-1].is_dir():
        raise RepairError(f'MATLAB 缺少本机运行库目录：{paths[-1]}')
    current = f'{sys.version_info.major}_{sys.version_info.minor}'
    patterns = [f'matlabengineforpython{current}*.pyd']
    if sys.version_info[:2] >= (3, 11):
        patterns.append('matlabengineforpython_abi3*.pyd')
    binaries = [file for directory in paths if directory.is_dir() for pattern in patterns for file in directory.glob(pattern)]
    if not binaries:
        raise RepairError('MATLAB 本机安装缺少当前 Python 的 Engine 二进制模块（' +
                          ', '.join(patterns) + '）。请使用 MATLAB 安装介质补齐；不应复制其他版本 DLL。')
    return [str(path.resolve()) for path in paths if path.is_dir()], [str(path.resolve()) for path in binaries]


def interface_source(project, root, release):
    local = Path(root) / 'extern' / 'engines' / 'python'
    # Use the official release-specific interface when the 1.20 bundle contains
    # copied older glue code. Native binaries are still required from local MATLAB.
    if release == 'R2025b':
        vendor = Path(project) / 'offline-engine-support' / 'matlabengine-25.2.2'
        package = vendor / 'src' / 'matlab'
        provenance = read_json(vendor / 'PHM_PROVENANCE.json')
        if (package / 'engine' / '__init__.py').is_file() and provenance.get('matlab_release') == release:
            return package, 'MathWorks 官方 R2025b 接口 25.2.2（补丁内置）'
    for package in (local / 'src' / 'matlab', local / 'dist' / 'matlab'):
        if (package / '__init__.py').is_file() and (package / 'engine' / '__init__.py').is_file():
            return package, '本机 MATLAB 自带接口'
    raise RepairError(f'{release} 的本机 Engine 接口源文件不完整；请从该版本 MATLAB 安装介质补齐。')


def bootstrap_text(paths):
    return ('# Generated by PHM; native libraries remain in the selected MATLAB.\n'
            'import os, sys\n'
            f'PATHS = {paths!r}\n'
            '_handles = []\n'
            'for path in reversed(PATHS):\n'
            '    if os.path.isdir(path):\n'
            '        if path not in sys.path: sys.path.insert(0, path)\n'
            '        os.environ["PATH"] = path + os.pathsep + os.environ.get("PATH", "")\n'
            '        if hasattr(os, "add_dll_directory"):\n'
            '            _handles.append(os.add_dll_directory(path))\n')


PROBE = r'''
import json, os, sys, traceback
from pathlib import Path
spec = json.loads(sys.argv[1])
handles = []
for item in reversed(spec['native_paths']):
    sys.path.insert(0, item)
    os.environ['PATH'] = item + os.pathsep + os.environ.get('PATH', '')
    if hasattr(os, 'add_dll_directory'):
        handles.append(os.add_dll_directory(item))
sys.path.insert(0, spec['package_parent'])
result = {'ok': False, 'stage': 'import', 'python': sys.executable}
eng = None
try:
    import matlab.engine
    result['engine_file'] = matlab.engine.__file__
    expected = (Path(spec['package_parent']) / 'matlab' / 'engine' / '__init__.py').resolve()
    if Path(matlab.engine.__file__).resolve() != expected:
        raise RuntimeError('Engine imported from a different Python environment')
    if spec['startup']:
        result['stage'] = 'start_matlab'
        eng = matlab.engine.start_matlab('-nodesktop -nosplash')
        result['matlab_root'] = str(eng.matlabroot())
        if Path(result['matlab_root']).resolve() != Path(spec['matlab_root']).resolve():
            raise RuntimeError('Engine started a different MATLAB installation')
        result['release'] = str(eng.version('-release'))
        if result['release'].removeprefix('R') != spec['release'].removeprefix('R'):
            raise RuntimeError('Actual MATLAB release differs from selected installation')
        result['sqrt_4'] = float(eng.sqrt(4.0))
        if result['sqrt_4'] != 2.0:
            raise RuntimeError('MATLAB calculation check failed')
        result['simulink_licensed'] = bool(eng.license('test', 'Simulink'))
    result['ok'] = True
    result['stage'] = 'complete'
except Exception as exc:
    result['error'] = f'{type(exc).__name__}: {exc}'
    traceback.print_exc()
finally:
    if eng is not None:
        try: eng.quit()
        except Exception as exc: result['quit_warning'] = str(exc)
print('PHM_ENGINE_RESULT=' + json.dumps(result, ensure_ascii=True), flush=True)
'''


def probe_engine(package_parent, root, release, paths, startup=False, timeout=180):
    spec = {'package_parent': str(package_parent), 'matlab_root': str(root),
            'release': release, 'native_paths': paths, 'startup': startup}
    env = os.environ.copy()
    env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONNOUSERSITE='1')
    try:
        process = subprocess.run([sys.executable, '-c', PROBE, json.dumps(spec)],
                                 cwd=package_parent, env=env, capture_output=True,
                                 text=True, encoding='utf-8', errors='replace', timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return {'ok': False, 'stage': 'timeout', 'error': f'MATLAB 检查超过 {timeout} 秒；请检查许可证及首次启动弹窗。'}, str(exc)
    markers = [line for line in process.stdout.splitlines() if line.startswith('PHM_ENGINE_RESULT=')]
    result = json.loads(markers[-1].split('=', 1)[1]) if markers else {
        'ok': False, 'stage': 'process', 'error': f'Engine 检查进程异常退出：{process.returncode}'}
    return result, process.stdout + '\n' + process.stderr


def _within(path, parent):
    path, parent = Path(path).resolve(), Path(parent).resolve()
    return path != parent and parent in path.parents


def ensure_platform_stopped(project):
    marker = Path(project) / 'logs' / 'server-process.json'
    record = read_json(marker)
    pid = record.get('process_id')
    if not pid or os.name != 'nt':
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
                raise RepairError('平台服务仍在运行，请先双击 stop_phm_platform.bat，再运行修复。')
        finally:
            kernel.CloseHandle(handle)


def restore_backup(project, backup):
    project, backup = Path(project).resolve(), Path(backup).resolve()
    if not _within(backup, project / 'logs' / 'engine-repair-backups'):
        raise RepairError('回退目录必须位于当前项目 logs/engine-repair-backups 中。')
    manifest = read_json(backup / 'manifest.json')
    if manifest.get('project') != str(project):
        raise RepairError('该备份不属于当前项目。')
    for record in manifest['files']:
        target = project / record['relative']
        if not _within(target, project):
            raise RepairError('备份清单包含无效路径。')
        if record['existed'] and not (backup / record['saved']).exists():
            raise RepairError('备份文件不完整，未执行回退。')
    for record in reversed(manifest['files']):
        target, saved = project / record['relative'], backup / record['saved']
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
        if record['existed']:
            target.parent.mkdir(parents=True, exist_ok=True)
            if saved.is_dir():
                shutil.copytree(saved, target)
            else:
                shutil.copy2(saved, target)
    return manifest


def deploy(project, site_dir, candidate, paths, root, release, startup=False):
    project, site_dir = Path(project).resolve(), Path(site_dir).resolve()
    if not _within(site_dir, project):
        raise RepairError('Engine 只能安装到当前项目内的 Python 环境。')
    if not _within(site_dir, project / 'runtime') and not _within(site_dir, project / '.venv'):
        # Isolated test/development environments may use another in-project layout.
        if site_dir.name != 'site-packages':
            raise RepairError('安装目标必须是项目 Python 的 site-packages。')
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup = project / 'logs' / 'engine-repair-backups' / stamp
    backup.mkdir(parents=True)
    config = project / 'config' / 'matlab_runtime.json'
    targets = [site_dir / 'matlab', site_dir / HOOK, site_dir / PTH, config]
    manifest = {'project': str(project), 'matlab_root': str(root), 'release': release, 'files': []}
    for index, target in enumerate(targets):
        linked = target.is_symlink() or (hasattr(target, 'is_junction') and target.is_junction())
        if linked or not _within(target, project):
            raise RepairError('拒绝替换符号链接或项目外路径。')
        record = {'relative': str(target.relative_to(project)), 'saved': f'original/{index}', 'existed': target.exists()}
        manifest['files'].append(record)
        if target.exists():
            saved = backup / record['saved']
            saved.parent.mkdir(parents=True, exist_ok=True)
            if target.is_dir():
                shutil.copytree(target, saved)
            else:
                shutil.copy2(target, saved)
    atomic_json(backup / 'manifest.json', manifest)
    try:
        site_dir.mkdir(parents=True, exist_ok=True)
        if targets[0].exists():
            shutil.rmtree(targets[0])
        shutil.copytree(Path(candidate) / 'matlab', targets[0])
        targets[1].write_text(bootstrap_text(paths), encoding='utf-8')
        targets[2].write_text('import _phm_matlab_engine_paths\n', encoding='ascii')
        config_data = read_json(config)
        config_data['matlab_root'] = str(root)
        atomic_json(config, config_data)
        result, output = probe_engine(site_dir, root, release, paths, startup=startup)
        (backup / 'verification.log').write_text(output, encoding='utf-8')
        if not result['ok']:
            raise RepairError(result.get('error', 'Engine 安装后检查失败'))
    except Exception:
        restore_backup(project, backup)
        raise
    result['backup'] = str(backup)
    return result


def repair(project, root, startup=False, site_dir=None):
    project, root = Path(project).resolve(), installation_root(root)
    ensure_platform_stopped(project)
    if struct.calcsize('P') != 8:
        raise RepairError('需要 64 位 Python。')
    release = matlab_release(root)
    package, source_label = interface_source(project, root, release)
    current = f'{sys.version_info.major}.{sys.version_info.minor}'
    supported = supported_python(package)
    if current not in supported:
        raise RepairError(f'{release} 的 Engine 支持 Python {", ".join(supported)}；当前为 {current}。')
    paths, binaries = native_paths(root)
    print(f'MATLAB：{root}，{release}\nPython：{sys.executable}\n接口来源：{source_label}', flush=True)
    work = project / 'logs' / 'engine-repair-work'
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='candidate-', dir=work) as folder:
        candidate = Path(folder)
        shutil.copytree(package, candidate / 'matlab', ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyd', '*.dll', 'win64'))
        arch = candidate / 'matlab' / 'engine' / '_arch.txt'
        engine_dir = root / 'extern' / 'engines' / 'python' / 'dist' / 'matlab' / 'engine' / 'win64'
        arch.write_text('\n'.join(['win64', str(root / 'bin' / 'win64'), str(engine_dir), str(root / 'extern' / 'bin' / 'win64')]) + '\n', encoding='utf-8')
        result, output = probe_engine(candidate, root, release, paths)
        (project / 'logs' / 'matlab-engine-setup.log').write_text(output, encoding='utf-8')
        if not result['ok']:
            raise RepairError('本机接口预检失败：' + result.get('error', '请查看日志'))
        destination = Path(site_dir) if site_dir else Path(sysconfig.get_path('purelib'))
        print('本机接口预检通过，正在备份并安装。' + ('随后启动 MATLAB 检查。' if startup else ''), flush=True)
        result = deploy(project, destination, candidate, paths, root, release, startup=startup)
    result.update({'matlab_root': str(root), 'release': release, 'python_version': current,
                   'native_modules': binaries, 'source': source_label, 'startup_checked': startup})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='PHM MATLAB Engine 离线修复')
    parser.add_argument('--matlab-root')
    parser.add_argument('--interactive', action='store_true')
    parser.add_argument('--verify-startup', action='store_true')
    parser.add_argument('--rollback', help='logs/engine-repair-backups 下的备份目录')
    args = parser.parse_args(argv)
    project = Path(__file__).resolve().parent
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    report = {'ok': False, 'python': sys.executable, 'project': str(project)}
    try:
        if args.rollback:
            ensure_platform_stopped(project)
            restore_backup(project, args.rollback)
            print('Engine 文件和配置已回退，请重新启动平台。', flush=True)
            return 0
        root = select_matlab(project, args.matlab_root, args.interactive)
        report.update(repair(project, root, startup=args.verify_startup))
        if report.get('simulink_licensed') is False:
            print('Engine 已修复且 MATLAB 启动成功，但 Simulink 许可证不可用。请联系许可证管理员。', flush=True)
            code = 2
        else:
            print('Engine 修复通过。请重新启动 PHM；模型求解仍需在平台实际提交验证。', flush=True)
            code = 0
        print('备份目录：' + report['backup'], flush=True)
    except Exception as exc:
        report.update(error=f'{type(exc).__name__}: {exc}')
        print('修复未通过：' + report['error'], flush=True)
        (project / 'logs').mkdir(exist_ok=True)
        with (project / 'logs' / 'matlab-engine-setup.log').open('a', encoding='utf-8') as handle:
            handle.write('\n' + traceback.format_exc())
        code = 1
    atomic_json(project / 'logs' / 'matlab-engine-repair-result.json', report)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
