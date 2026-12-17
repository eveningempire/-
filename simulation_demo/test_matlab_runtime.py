import json
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from .matlab_runtime import engine_status, read_config, release_at, save_root


class MatlabRuntimeTests(SimpleTestCase):
    def test_release_comes_from_installation_and_not_developer_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'VersionInfo.xml').write_text('<release>R2012b</release>', encoding='utf-8')
            self.assertEqual(release_at(root), 'R2012b')
            with patch('simulation_demo.matlab_runtime.installations', return_value=[{'root': str(root), 'release': 'R2012b'}]), patch('simulation_demo.matlab_runtime.read_config', return_value={}), patch('simulation_demo.matlab_runtime.importlib.import_module', side_effect=ImportError('missing')), patch.dict('os.environ', {'PHM_MATLAB_ROOT': ''}):
                status = engine_status()
                self.assertEqual(status['matlab_release'], 'R2012b')
                self.assertTrue(any('R2023a' in message for message in status['problems']))

    def test_invalid_installation_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesMessage(ValueError, 'bin/matlab.exe'):
                save_root(directory)

    def test_root_bin_and_executable_paths_save_the_same_installation(self):
        with tempfile.TemporaryDirectory() as directory, override_settings(BASE_DIR=Path(directory)):
            root = Path(directory) / 'MATLAB2025b'
            (root / 'bin' / 'win64').mkdir(parents=True)
            (root / 'bin' / 'matlab.exe').touch()
            for path in (root, root / 'bin', root / 'bin' / 'matlab.exe', root / 'bin' / 'win64'):
                with self.subTest(path=path):
                    save_root(f'"{path}"')
                    self.assertEqual(read_config()['matlab_root'], str(root.resolve()))

    def test_windows_utf8_bom_configuration_is_readable(self):
        with tempfile.TemporaryDirectory() as directory, override_settings(BASE_DIR=Path(directory)):
            path = Path(directory) / 'config' / 'matlab_runtime.json'
            path.parent.mkdir()
            path.write_text(json.dumps({'matlab_root': directory}), encoding='utf-8-sig')
            self.assertEqual(read_config()['matlab_root'], directory)

    def test_broken_copied_engine_is_reported_as_unavailable(self):
        with patch('simulation_demo.matlab_runtime.installations', return_value=[]), \
             patch('simulation_demo.matlab_runtime.read_config', return_value={}), \
             patch('simulation_demo.matlab_runtime.importlib.import_module', side_effect=ValueError('stale _arch.txt')), \
             patch.dict('os.environ', {'PHM_MATLAB_ROOT': ''}):
            status = engine_status()
        self.assertFalse(status['matlab_engine'])
        self.assertTrue(any('stale _arch.txt' in item for item in status['problems']))

    def test_fault_catalog_never_imports_matlab(self):
        import builtins
        from .simulink import fault_catalog
        original_import = builtins.__import__

        def without_matlab(name, *args, **kwargs):
            if name == 'matlab' or name.startswith('matlab.'):
                raise AssertionError('fault catalog must not import Engine')
            return original_import(name, *args, **kwargs)

        with patch('builtins.__import__', side_effect=without_matlab):
            self.assertIn('泵气蚀', fault_catalog()['动力'])
