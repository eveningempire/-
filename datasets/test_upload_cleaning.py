import csv
import io
import json
from pathlib import Path
import tempfile
import hashlib

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from .models import Dataset
from .upload_cleaning import clean_bytes, UploadExcluded


class CleaningRulesTests(SimpleTestCase):
    def read(self, text, **policy):
        data, report = clean_bytes(text.encode('gb18030'), '压力.txt', policy)
        return list(csv.DictReader(io.StringIO(data.read().decode('utf-8-sig')))), report

    def test_sort_keeps_rows_and_precision_negative_times_and_first_sample(self):
        rows, report = self.read('t(s) P(MPa)\n-59.933000 100.256687\n-59.962900 88.4691856\n-59.942900 99.7441874\n')
        self.assertEqual([row['t(s)'] for row in rows], ['-59.962900', '-59.942900', '-59.933000'])
        self.assertEqual(rows[0]['P(MPa)'], '88.4691856')
        self.assertEqual(rows[-1]['P(MPa)'], '100.256687')
        self.assertTrue(report['reordered'])

    def test_invalid_rows_blank_lines_and_malformed_fields_are_counted(self):
        rows, report = self.read('time,P\n2,20\nwrong,1\n\n0,10\n1,NaN\n1,11,extra\n1,11\n3,Inf\n')
        self.assertEqual([row['P'] for row in rows], ['10', '11', '20'])
        self.assertEqual(report['invalid_rows'], 4)
        self.assertEqual(report['blank_rows'], 1)

    def test_default_hex_rule_excludes_entire_file(self):
        for token in ('0x10', '0X10'):
            with self.subTest(token=token), self.assertRaises(UploadExcluded) as error:
                self.read(f'time,P\n0,10\n1,{token}\n2,12\n3,13\n')
            self.assertIn('整文件', error.exception.report['reason'])

    def test_optional_hex_row_policy_does_not_decode_unknown_protocol(self):
        rows, report = self.read('time,P\n0,10\n1,0x10\n2,12\n3,13\n', hex_policy='exclude_rows')
        self.assertEqual([row['time'] for row in rows], ['0', '2', '3'])
        self.assertEqual(report['hex_rows'], 1)

    def test_identical_duplicates_collapse_and_conflicting_timestamp_groups_are_removed(self):
        rows, report = self.read('time,P\n0,10\n0.0,10.0\n1,11\n1,99\n2,12\n3,13\n')
        self.assertEqual([row['time'] for row in rows], ['0', '2', '3'])
        self.assertEqual(report['duplicate_rows'], 1)
        self.assertEqual(report['conflicting_rows'], 2)
        self.assertEqual(report['conflicting_timestamps'], 1)

    def test_empty_header_only_and_short_records_are_excluded(self):
        for content in ('', 'time,P\n', 'time,P\n0,10\n', 'time,P\n0,10\n1,11\n'):
            with self.subTest(content=content), self.assertRaises(UploadExcluded):
                self.read(content)

    def test_headerless_two_column_recorder_keeps_first_sample(self):
        rows, report = self.read('-2 20\n-3 30\n-1 10\n')
        self.assertEqual(rows, [{'time': '-3', '压力': '30'}, {'time': '-2', '压力': '20'}, {'time': '-1', '压力': '10'}])
        self.assertTrue(report['header_inferred'])

    def test_invalid_fault_labels_are_not_features_and_not_invented(self):
        rows, report = self.read('time,P,FaultFlag\n0,1,0\n1,2,5\n2,3,1\n3,4,0\n')
        self.assertEqual([row['FaultFlag'] for row in rows], ['0', '1', '0'])
        self.assertEqual(report['invalid_rows'], 1)


class CleaningUploadTests(TestCase):
    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        config = override_settings(MEDIA_ROOT=self.media.name)
        config.enable()
        self.addCleanup(config.disable)
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user('clean-admin', is_staff=True))

    def folder(self, files, **fields):
        return self.client.post('/api/v1/datasets/folder-import/', {
            'folder_name': '批次', 'cleaning': json.dumps({'enabled': True}), **fields,
            'files': [SimpleUploadedFile(name, data) for name, data in files],
            'metadata': json.dumps({str(i): {'source_path': '批次/'+name} for i, (name, _) in enumerate(files)})
        }, format='multipart')

    def test_mixed_folder_filters_sorts_and_preserves_original_excluded_files(self):
        raw = b'time,P\n2,20\n0,10\n1,11\nbad,13\n'
        excluded = b'time,Q\n0,0x10\n1,20\n2,30\n'
        response = self.folder([('p.txt', raw), ('hex.txt', excluded), ('empty.txt', b''), ('one.txt', b'time,T\n0,10\n')])
        self.assertEqual(response.status_code, 201, response.data)
        dataset = Dataset.objects.get()
        self.assertEqual(dataset.batch_info['source_count'], 1)
        summary = response.data['batch_info']['import_summary']
        self.assertEqual(summary['excluded_files'], 3)
        self.assertEqual(summary['accepted_files'], 1)
        self.assertEqual(summary['reordered_files'], 1)
        self.assertEqual(summary['removed_rows'], 1)
        source = dataset.batch_info['sources'][0]
        sample = self.client.get(f'/api/v1/datasets/{dataset.pk}/samples/', {'source_id': source['source_id']})
        self.assertEqual([row['time'] for row in sample.data['rows']], ['0', '1', '2'])
        original = self.client.get(f'/api/v1/datasets/{dataset.pk}/original/', {'source_id': source['source_id']})
        self.assertEqual(b''.join(original.streaming_content), raw)
        report = self.client.get(f'/api/v1/datasets/{dataset.pk}/cleaning-report/').data
        self.assertNotIn('original_file', json.dumps(report))
        skipped = next(item for item in report['files'] if item['file_name'] == 'hex.txt')
        download = self.client.get(f'/api/v1/datasets/{dataset.pk}/original/', {'source_id': skipped['source_id']})
        self.assertEqual(b''.join(download.streaming_content), excluded)
        self.assertEqual(self.client.get(f'/api/v1/datasets/{dataset.pk}/original/', {'source_id': '../../outside'}).status_code, 404)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.delete(f'/api/v1/datasets/{dataset.pk}/').status_code, 204)
        self.assertFalse(any(file.is_file() for file in Path(self.media.name).rglob('*')))

    def test_all_excluded_returns_list_and_leaves_no_database_or_storage_files(self):
        response = self.folder([('a.txt', b''), ('b.txt', b'time,P\n0,0x11\n')])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(response.data['cleaning_reports']), 2)
        self.assertFalse(Dataset.objects.exists())
        self.assertFalse(any(file.is_file() for file in Path(self.media.name).rglob('*')))

    def test_invalid_schema_files_are_excluded_without_blocking_other_channels(self):
        wide = ('time,'+','.join(f'p{i}' for i in range(2002))+'\n').encode()
        response = self.folder([('ok.txt', b'time,P\n0,1\n1,2\n2,3\n'),
                                ('badtime.txt', b'time,t\n0,1\n1,2\n2,3\n'),
                                ('wide.txt', wide)])
        self.assertEqual(response.status_code, 201, response.data)
        summary = response.data['batch_info']['import_summary']
        self.assertEqual(summary['accepted_files'], 1)
        self.assertEqual(summary['excluded_files'], 2)

    def test_cleaned_single_file_supports_original_download_and_no_local_path_leak(self):
        raw = b'time,P\n2,12\n0,10\n1,11\n'
        response = self.client.post('/api/v1/datasets/', {'file': SimpleUploadedFile('p.txt', raw)}, format='multipart')
        self.assertEqual(response.status_code, 201, response.data)
        dataset = Dataset.objects.get()
        download = self.client.get(f'/api/v1/datasets/{dataset.pk}/original/')
        self.assertEqual(b''.join(download.streaming_content), raw)
        detail = self.client.get(f'/api/v1/datasets/{dataset.pk}/').data
        self.assertNotIn('original_upload', detail['batch_info'])
        self.assertNotIn('upload_audit', detail['batch_info'])

    def test_disable_cleanup_retains_strict_merge_failure(self):
        response = self.folder([('a.txt', b'time,P\n2,12\n0,10\n1,11\n')], cleaning=json.dumps({'enabled': False}))
        self.assertEqual(response.status_code, 400)
        self.assertIn('严格递增', response.data['detail'])

    def test_close_distinct_timestamps_are_not_rounded_to_duplicates_during_merge(self):
        response = self.folder([('p.txt', b'time,P\n0.10000000000000003,3\n0.10000000000000001,1\n0.10000000000000002,2\n')])
        self.assertEqual(response.status_code, 201, response.data)
        dataset = Dataset.objects.get()
        self.assertEqual(dataset.batch_info['row_count'], 3)
        samples = self.client.get(f'/api/v1/datasets/{dataset.pk}/samples/').data['rows']
        self.assertEqual([float(row['P']) for row in samples], [1, 2, 3])
        self.assertEqual(len({float(row['time']) for row in samples}), 3)

    def test_1101_short_channels_are_kept_without_499_parameter_failure(self):
        response = self.folder([(f'p{i}.txt', b'time,P\n0,1\n1,2\n2,3\n') for i in range(1101)])
        self.assertEqual(response.status_code, 201, str(response.data)[:1000])
        dataset = Dataset.objects.get()
        self.assertEqual(dataset.batch_info['source_count'], 1101)
        self.assertEqual(len(dataset.batch_info['signals']), 1101)
        self.assertEqual(len(self.client.get(f'/api/v1/datasets/{dataset.pk}/samples/').data['columns']), 1102)

    def test_cleaned_single_channel_runs_generic_diagnosis(self):
        raw = ('time,P\n'+''.join(f'{i},{10 if i>=20 else 1}\n' for i in reversed(range(40)))).encode()
        result = self.folder([('p.txt', raw)])
        self.assertEqual(result.status_code, 201)
        response = self.client.post('/api/v1/fault-diagnosis/predict/', {'dataset_id': result.data['id'],
            'algorithm': 'hier14', 'parameters': {'input_mode': 'generic', 'window_size': 8, 'stride': 4}}, format='json')
        self.assertEqual(response.status_code, 200, response.json())
        self.assertEqual(response.json()['result']['prediction_mode'], 'generic_anomaly')

    def test_no_common_timeline_merges_cleaned_files_and_keeps_source_access(self):
        response = self.folder([('a.txt', b'time,P\n0,10\n1,11\n2,12\n'),
                                ('b.txt', b'time,temperature\n12,20\n11,21\n10,22\n')])
        self.assertEqual(response.status_code, 201, response.data)
        dataset = Dataset.objects.get()
        self.assertEqual(dataset.batch_info['alignment'], 'linear_union_interval')
        self.assertFalse(dataset.batch_info.get('stale'))
        self.assertEqual(dataset.batch_info['source_count'], 2)
        self.assertEqual(self.client.get(f'/api/v1/datasets/{dataset.pk}/samples/').status_code, 200)
        source = dataset.batch_info['sources'][0]
        samples = self.client.get(f'/api/v1/datasets/{dataset.pk}/samples/', {'source_id': source['source_id']})
        self.assertEqual(samples.status_code, 200)
        self.assertEqual(len(samples.data['rows']), 3)

    def test_rebuild_keeps_cleaning_report(self):
        response = self.folder([('a.txt', b'time,P\n2,12\n1,11\n0,10\n'), ('skip.txt', b'')])
        dataset = Dataset.objects.get()
        result = self.client.post(f'/api/v1/datasets/{dataset.pk}/rebuild-batch/')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.data['batch_info']['import_summary']['excluded_files'], 1)

    def test_cleaned_reimport_updates_original_even_if_normalized_values_are_identical(self):
        from .batches import import_batch_files, batch_identity
        identity = batch_identity('folder/a.txt')
        first = b'time,P\n2,12\n0,10\n1,11\n'
        second = b'time,P\n0,10\n1,11\n2,12\n'
        with self.captureOnCommitCallbacks(execute=True):
            dataset, _ = import_batch_files([(SimpleUploadedFile('a.txt', first), {'source_path': 'folder/a.txt'})], identity)
        first_original = dataset.batch_info['sources'][0]['original_file']
        with self.captureOnCommitCallbacks(execute=True):
            dataset, _ = import_batch_files([(SimpleUploadedFile('a.txt', second), {'source_path': 'folder/a.txt'})], identity)
        self.assertEqual(Dataset.objects.count(), 1)
        source = dataset.batch_info['sources'][0]
        self.assertEqual((Path(self.media.name)/source['original_file']).read_bytes(), second)
        self.assertFalse((Path(self.media.name)/first_original).exists())
        self.assertFalse(source['cleanup']['reordered'])


class UploadPatchInstallerTests(SimpleTestCase):
    def test_failed_system_check_rolls_back_overwrites_and_new_files(self):
        import install_data_upload_patch as installer
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            payload = root/'patch'/'payload'
            payload.mkdir(parents=True)
            (root/'existing.py').write_bytes(b'original')
            (payload/'existing.py').write_bytes(b'updated')
            (payload/'new.py').write_bytes(b'added')
            manifest = {'patch': 'test', 'files': [{'path': name, 'sha256': hashlib.sha256((payload/name).read_bytes()).hexdigest()} for name in ('existing.py','new.py')]}
            def failure():
                raise RuntimeError('check failed')
            with self.assertRaisesRegex(RuntimeError, 'check failed'):
                installer.install(root, payload, manifest, failure)
            self.assertEqual((root/'existing.py').read_bytes(), b'original')
            self.assertFalse((root/'new.py').exists())

    def test_bad_hash_stops_before_any_files_are_replaced(self):
        import install_data_upload_patch as installer
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            payload = root/'payload'
            payload.mkdir()
            (payload/'source.py').write_bytes(b'changed')
            (root/'source.py').write_bytes(b'original')
            with self.assertRaisesRegex(RuntimeError, '校验失败'):
                installer.install(root, payload, {'patch': 'test','files': [{'path':'source.py','sha256':'wrong'}]})
            self.assertEqual((root/'source.py').read_bytes(), b'original')
