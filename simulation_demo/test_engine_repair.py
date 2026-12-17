import json
import sys
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import phm_engine_repair as repair
import install_engine_patch as installer
import hashlib


class EngineRepairTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        self.root = self.project / 'MATLAB'
        (self.root / 'bin' / 'win64').mkdir(parents=True)
        (self.root / 'bin' / 'matlab.exe').touch()
        (self.root / 'VersionInfo.xml').write_text('<release>R2025b</release>', encoding='utf-8')
        self.package = self.project / 'candidate' / 'matlab'
        (self.package / 'engine').mkdir(parents=True)
        (self.package / '__init__.py').write_text('# new interface', encoding='utf-8')
        (self.package / 'engine' / '__init__.py').write_text("_supported_versions = ['3_9','3_10','3_11','3_12']", encoding='utf-8')
        self.site = self.project / 'runtime' / 'Lib' / 'site-packages'
        (self.site / 'matlab').mkdir(parents=True)
        (self.site / 'matlab' / '__init__.py').write_text('# old interface', encoding='utf-8')
        (self.project / 'config').mkdir()
        self.config = self.project / 'config' / 'matlab_runtime.json'
        self.config.write_text(json.dumps({'matlab_root': 'old-machine', 'other': 42}), encoding='utf-8')

    def test_bin_and_executable_resolve_to_root(self):
        for value in (self.root, self.root / 'bin', self.root / 'bin' / 'matlab.exe', self.root / 'bin' / 'win64'):
            self.assertEqual(repair.installation_root(value), self.root)

    def test_missing_native_module_fails_before_changing_installed_package(self):
        with self.assertRaisesRegex(repair.RepairError, '二进制模块'):
            repair.native_paths(self.root)
        self.assertEqual((self.site / 'matlab' / '__init__.py').read_text(), '# old interface')

    def test_vendor_interface_is_not_used_for_a_different_matlab_release(self):
        with self.assertRaisesRegex(repair.RepairError, 'R2024b'):
            repair.interface_source(self.project, self.root, 'R2024b')

    @patch('phm_engine_repair.probe_engine', return_value=({'ok': False, 'error': 'DLL cannot load'}, 'failed'))
    def test_failed_install_restores_package_hook_and_config(self, probe):
        original = self.config.read_bytes()
        with self.assertRaisesRegex(repair.RepairError, 'DLL cannot load'):
            repair.deploy(self.project, self.site, self.package.parent, [], self.root, 'R2025b')
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual((self.site / 'matlab' / '__init__.py').read_text(), '# old interface')
        self.assertFalse((self.site / repair.PTH).exists())
        self.assertFalse((self.site / repair.HOOK).exists())

    @patch('phm_engine_repair.probe_engine', return_value=({'ok': True}, 'passed'))
    def test_success_preserves_other_config_and_can_roll_back(self, probe):
        result = repair.deploy(self.project, self.site, self.package.parent, [str(self.root / 'bin' / 'win64')], self.root, 'R2025b')
        self.assertEqual(repair.read_json(self.config)['other'], 42)
        self.assertEqual(repair.read_json(self.config)['matlab_root'], str(self.root))
        self.assertTrue((self.site / repair.PTH).is_file())
        repair.restore_backup(self.project, result['backup'])
        self.assertEqual(repair.read_json(self.config)['matlab_root'], 'old-machine')
        self.assertEqual((self.site / 'matlab' / '__init__.py').read_text(), '# old interface')

    def test_install_refuses_a_python_environment_outside_project(self):
        with tempfile.TemporaryDirectory() as outside:
            with self.assertRaisesRegex(repair.RepairError, '当前项目'):
                repair.deploy(self.project, Path(outside), self.package.parent, [], self.root, 'R2025b')

    def test_constant_parser_accepts_official_supported_python_versions(self):
        self.assertEqual(repair.supported_python(self.package), ['3.9', '3.10', '3.11', '3.12'])

    @patch.dict('os.environ', {'PHM_MATLAB_ROOT': ''})
    def test_selected_existing_config_is_used_without_contacting_a_service(self):
        repair.atomic_json(self.config, {'matlab_root': str(self.root)})
        self.assertEqual(repair.select_matlab(self.project), self.root)

    def test_patch_installer_verifies_hash_before_replacing_any_file(self):
        payload = self.project / 'patch' / 'payload'
        payload.mkdir(parents=True)
        (payload / 'module.py').write_text('damaged', encoding='utf-8')
        (self.project / 'module.py').write_text('original', encoding='utf-8')
        manifest = {'patch': 'test', 'files': [{'path': 'module.py', 'sha256': hashlib.sha256(b'expected').hexdigest()}]}
        with self.assertRaisesRegex(RuntimeError, '损坏'):
            installer.install(self.project, payload, manifest)
        self.assertEqual((self.project / 'module.py').read_text(), 'original')

    def test_patch_installer_backs_up_and_restores_existing_and_new_files(self):
        payload = self.project / 'patch' / 'payload'
        payload.mkdir(parents=True)
        (payload / 'module.py').write_bytes(b'new')
        (payload / 'additional.py').write_bytes(b'added')
        (self.project / 'module.py').write_bytes(b'original')
        manifest = {'patch': 'test', 'files': [
            {'path': name, 'sha256': hashlib.sha256((payload / name).read_bytes()).hexdigest()}
            for name in ('module.py', 'additional.py')]}
        backup = installer.install(self.project, payload, manifest)
        self.assertEqual((self.project / 'module.py').read_bytes(), b'new')
        installer.restore(self.project, backup)
        self.assertEqual((self.project / 'module.py').read_bytes(), b'original')
        self.assertFalse((self.project / 'additional.py').exists())
