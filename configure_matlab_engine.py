"""Configure this computer's Engine without contacting package indexes."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'phm_backend.settings')


def configure():
    from phm_engine_repair import main, read_json, select_matlab
    try:
        root = select_matlab(ROOT)
    except Exception as exc:
        configured = os.environ.get('PHM_MATLAB_ROOT') or read_json(ROOT / 'config' / 'matlab_runtime.json').get('matlab_root')
        if not configured:
            print('未找到唯一 MATLAB 安装；离线功能仍可用。实时仿真请先保存本机目录。', flush=True)
            return 0
        print(f'MATLAB 配置不可用：{exc}。请双击 repair_matlab_engine.bat。', flush=True)
        return 1
    try:
        from simulation_demo.matlab_runtime import engine_status
        status = engine_status()
        if status.get('matlab_engine') and status.get('engine_root') and Path(status['engine_root']).resolve() == root:
            print('MATLAB Engine 导入及目录检查通过。', flush=True)
            return 0
    except Exception:
        pass
    return main(['--matlab-root', str(root)])


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    sys.exit(configure())
