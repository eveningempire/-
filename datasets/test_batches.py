import json
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, SimpleTestCase, override_settings
from rest_framework.test import APIClient

from .batch_processing import iter_rows
from .batches import batch_identity
from .models import Dataset


class BatchIdentityTests(SimpleTestCase):
    def test_folder_isolation_and_recorder_subfolder(self):
        a = batch_identity('项目/仿真1/select/压力.txt')
        b = batch_identity('项目/仿真1/select/温度.txt')
        other = batch_identity('项目/仿真2/select/压力.txt')
        self.assertEqual(a['batch_label'], '仿真1')
        self.assertEqual(a['batch_key'], b['batch_key'])
        self.assertNotEqual(a['batch_key'], other['batch_key'])
        self.assertIsNone(batch_identity('pressure.csv'))
        self.assertNotEqual(batch_identity('项目/仿真1/select/压力.txt', '同名')['batch_key'],
                            batch_identity('项目/仿真2/select/压力.txt', '同名')['batch_key'])

    def test_filename_stamp_and_explicit_batch(self):
        a = batch_identity('压力_20261014_190944.csv')
        self.assertEqual(a['batch_key'], batch_identity('温度_2026-10-14_19-09-44.csv')['batch_key'])
        self.assertNotEqual(a['batch_key'], batch_identity('温度_20261014_190945.csv')['batch_key'])
        self.assertEqual(a['batch_label'], '2026-10-14 19:09:44')
        self.assertEqual(batch_identity('a.csv', '热试车')['batch_key'], batch_identity('b.csv', '热试车')['batch_key'])


class BatchImportTests(TestCase):
    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        config = override_settings(MEDIA_ROOT=self.media.name)
        config.enable()
        self.addCleanup(config.disable)
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_user('batch-admin', is_staff=True))

    def upload(self, entries):
        return self.client.post('/api/v1/datasets/batch-import/', {
            'files': [SimpleUploadedFile(Path(path).name, text.encode('utf-8')) for path, text in entries],
            'metadata': json.dumps({str(index): {'source_path': path} for index, (path, _) in enumerate(entries)})
        }, format='multipart')

    def test_folder_import_creates_separate_batches_and_replayable_multichannel_csv(self):
        result = self.upload([
            ('项目/仿真1/select/压力.txt', 't(s) P(MPa)\n-2 1\n-1 2\n0 3\n1 4\n2 5\n'),
            ('项目/仿真1/select/温度.txt', 't(ms) T(K)\n-1500 10\n-500 20\n500 30\n1500 40\n'),
            ('项目/仿真2/select/压力.txt', 't(s) P(MPa)\n-2 90\n-1 91\n0 92\n'),
        ])
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data['imported'], 3)
        self.assertEqual(len(result.data['batches']), 2)
        merged = Dataset.objects.get(batch_label='仿真1', batch_role='merged')
        response = self.client.get(f'/api/v1/datasets/{merged.pk}/samples/?limit=2')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['parameter_columns'], ['P(MPa)', 'T(K)'])
        self.assertTrue(response.data['has_more'])
        self.assertEqual(response.data['total_rows'], 7)
        self.assertEqual(response.data['time_start'], -2)
        self.assertEqual(response.data['time_end'], 2)
        first = response.data['rows'][0]
        self.assertEqual(float(first['time']), -2)
        self.assertAlmostEqual(float(first['P(MPa)']), 1)
        self.assertEqual(first['T(K)'], '')
        self.assertIn('温度', response.data['signal_labels']['T(K)'])
        tail = self.client.get(f'/api/v1/datasets/{merged.pk}/samples/?offset=5&limit=2').data
        self.assertEqual(float(tail['rows'][-1]['time']), 2)
        self.assertFalse(tail['has_more'])
        self.assertEqual(merged.batch_info['source_count'], 2)
        self.assertEqual(Dataset.objects.count(), 2)
        self.assertEqual(Dataset.objects.filter(batch_role='member').count(), 0)

    def test_duplicate_signal_names_keep_both_channels(self):
        response = self.upload([
            ('仿真1/select/一级.csv', 'time,P\n0,1\n1,2\n2,3\n'),
            ('仿真1/select/二级.csv', 'time,P\n0,10\n1,20\n2,30\n'),
        ])
        self.assertEqual(response.data['batches'][0]['status'], 'merged')
        merged = Dataset.objects.get(batch_role='merged')
        samples = self.client.get(f'/api/v1/datasets/{merged.pk}/samples/').data
        self.assertEqual(set(samples['parameter_columns']), {'一级::P', '二级::P'})

    def test_disjoint_sources_merge_without_filling_outside_recorded_ranges(self):
        response = self.upload([
            ('仿真1/a.csv', 'time,P\n0,1\n1,2\n'),
            ('仿真1/b.csv', 'time,temperature\n10,3\n11,4\n'),
        ])
        self.assertEqual(response.data['imported'], 2)
        self.assertEqual(response.data['batches'][0]['status'], 'merged')
        merged = Dataset.objects.get()
        rows = self.client.get(f'/api/v1/datasets/{merged.pk}/samples/').data['rows']
        self.assertEqual([float(row['time']) for row in rows], [0, 1, 10, 11])
        self.assertEqual(rows[0]['temperature'], '')
        self.assertEqual(rows[-1]['P'], '')

    def test_missing_timestamp_does_not_fall_back_to_row_numbers(self):
        response = self.upload([('仿真1/a.csv', 'P,temperature\n1,2\n3,4\n')])
        self.assertIn('时间戳', response.data['batches'][0]['error'])

    def test_long_gaps_stay_missing_and_rebuild_uses_nested_files(self):
        a = 'time,P\n' + ''.join(f'{i},{i}\n' for i in range(14))
        b = 'time,temperature\n0,1\n1,2\n2,3\n11,12\n12,13\n13,14\n'
        self.upload([('仿真1/a.csv', a), ('仿真1/b.csv', b)])
        merged = Dataset.objects.get(batch_role='merged')
        self.assertGreater(merged.batch_info['gap_value_count'], 0)
        _, rows = iter_rows(merged.file.path)
        self.assertEqual(list(rows)[5]['temperature'], '')
        detail = self.client.get(f'/api/v1/datasets/{merged.pk}/').data
        source = next(item for item in detail['batch_info']['sources'] if item['name'] == 'b.csv')
        self.assertNotIn('file', source)
        self.assertNotIn('sha256', source)
        original = self.client.get(f'/api/v1/datasets/{merged.pk}/samples/?source_id={source["source_id"]}').data
        self.assertEqual(len(original['rows']), 6)
        self.assertEqual(original['columns'], ['time', 'temperature'])
        response = self.client.post(f'/api/v1/datasets/{merged.pk}/rebuild-batch/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['id'], merged.pk)
        self.assertEqual(response.data['batch_info']['source_count'], 2)

    def test_reimport_reuses_sources_and_keeps_one_record(self):
        entries = [('仿真1/a.csv', 'time,P\n0,1\n1,2\n2,3\n')]
        self.upload(entries)
        original = Dataset.objects.get()
        source = original.batch_info['sources'][0]
        self.upload(entries)
        original.refresh_from_db()
        self.assertEqual(Dataset.objects.count(), 1)
        self.assertEqual(original.batch_info['source_count'], 1)
        self.assertEqual(original.batch_info['sources'][0]['file'], source['file'])
        self.assertEqual(original.batch_info['sources'][0]['source_id'], source['source_id'])

    def test_failed_update_preserves_published_batch(self):
        self.upload([('仿真1/a.csv', 'time,P\n0,1\n1,2\n2,3\n')])
        original = Dataset.objects.get()
        snapshot, filename = original.batch_info, original.file.name
        result = self.upload([('仿真1/a.csv', 'time,P\n0,8\n1,9\n2,10\n'),
                              ('仿真1/b.csv', 'time,temperature\n11,1\n10,2\n')])
        self.assertEqual(result.data['failed'], 2)
        original.refresh_from_db()
        self.assertEqual(original.batch_info, snapshot)
        self.assertEqual(original.file.name, filename)
        response = self.client.get(f'/api/v1/datasets/{original.pk}/samples/').data
        self.assertEqual(float(response['rows'][0]['P']), 1)

    def test_nested_file_preview_detection_replay_and_download_do_not_create_records(self):
        pressure = 'time,P\n' + ''.join(f'{i},{1 if i<20 else 10}\n' for i in range(40))
        temperature = 'time,T\n' + ''.join(f'{i},100\n' for i in range(40))
        self.upload([('仿真1/p.csv', pressure), ('仿真1/t.csv', temperature)])
        merged = Dataset.objects.get()
        source = next(item for item in merged.batch_info['sources'] if item['name'] == 'p.csv')
        query = {'source_id': source['source_id']}
        preview = self.client.get(f'/api/v1/datasets/{merged.pk}/source-detail/', query)
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.data['columns'], ['time', 'P'])
        contract = self.client.get('/api/v1/fault-diagnosis/input-contract/', {'dataset_id': merged.pk, **query}).json()
        self.assertEqual(contract['parameter_columns'], ['P'])
        result = self.client.post('/api/v1/fault-diagnosis/predict/', {'dataset_id': merged.pk, **query,
            'algorithm': 'hier14', 'parameters': {'input_mode': 'generic', 'window_size': 8, 'stride': 4}}, format='json')
        self.assertEqual(result.status_code, 200, result.json())
        self.assertEqual(result.json()['result']['input_adaptation']['input_signals'], ['P'])
        self.assertEqual(result.json()['result']['batch_source']['source_id'], source['source_id'])
        replay = self.client.get(f'/api/v1/datasets/{merged.pk}/samples/', query).data
        self.assertEqual(replay['columns'], ['time', 'P'])
        self.assertEqual(len(replay['rows']), 40)
        self.assertEqual(replay['total_rows'], source['row_count'])
        download = self.client.get(f'/api/v1/datasets/{merged.pk}/download/', query)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(b''.join(download.streaming_content).decode('utf-8-sig'), pressure)
        self.assertEqual(len(self.client.get('/api/v1/datasets/').data), 1)
        self.assertEqual(Dataset.objects.count(), 1)
        self.assertEqual(self.client.get(f'/api/v1/datasets/{merged.pk}/samples/', {'source_id': '../../outside'}).status_code, 400)

    def test_deleting_batch_cleans_nested_files_and_preserves_independent_file(self):
        self.upload([('仿真1/a.csv', 'time,P\n0,1\n1,2\n')])
        batch = Dataset.objects.get()
        paths = [Path(source['file']) for source in batch.batch_info['sources']]
        standalone = self.client.post('/api/v1/datasets/', {'file': SimpleUploadedFile('独立.csv', b'time,T\n0,1\n1,2\n')}, format='multipart')
        self.assertEqual(standalone.status_code, 201)
        independent = Dataset.objects.get(pk=standalone.data['id'])
        self.assertEqual(independent.batch_role, '')
        self.assertEqual(self.client.delete(f'/api/v1/datasets/{batch.pk}/').status_code, 204)
        self.assertEqual(Dataset.objects.count(), 1)
        self.assertTrue(Path(independent.file.path).exists())
        self.assertTrue(all(not (Path(self.media.name) / path).exists() for path in paths))

    def test_merged_batch_runs_joint_detection_and_excludes_time_and_labels(self):
        content = 'time,P,FaultFlag\n' + ''.join(f'{i-20},{1 if i<20 else 10},{int(i>=20)}\n' for i in range(40))
        temperature = 'time,temperature\n' + ''.join(f'{i-20},100\n' for i in range(40))
        self.upload([('仿真1/p.csv', content), ('仿真1/t.csv', temperature)])
        merged = Dataset.objects.get(batch_role='merged')
        from fault_diagnosis.views import diagnose
        result = diagnose('hier14', merged.file.path, merged, {'input_mode': 'generic', 'window_size': 8, 'stride': 4})
        self.assertEqual(result['decision'], 'abnormal')
        self.assertEqual(set(result['input_adaptation']['input_signals']), {'P', 'temperature'})
        self.assertEqual({item['signal'] for item in result['evidence']}, {'P', 'temperature'})

    def test_failed_file_does_not_publish_incomplete_batch(self):
        response = self.client.post('/api/v1/datasets/batch-import/', {
            'files': [SimpleUploadedFile('a.csv', b'time,P\n0,1\n1,2\n'), SimpleUploadedFile('b.txt', b'\xff')],
            'cleaning': json.dumps({'enabled': False}),
            'metadata': json.dumps({'0': {'source_path': '仿真1/a.csv'}, '1': {'source_path': '仿真1/b.txt'}})
        }, format='multipart')
        self.assertEqual(response.data['failed'], 2)
        self.assertEqual(response.data['batches'][0]['status'], 'failed')
        self.assertFalse(Dataset.objects.filter(batch_role='merged').exists())

    def test_real_recorder_gaps_are_excluded_from_detection_windows(self):
        pressure = 'time,pressure\n' + ''.join(f'{i},{1 if i<30 else 10}\n' for i in range(80))
        temperature = 'time,temperature\n' + ''.join(f'{i},100\n' for i in range(80) if not 20 <= i <= 30)
        self.upload([('仿真1/p.csv', pressure), ('仿真1/t.csv', temperature)])
        merged = Dataset.objects.get(batch_role='merged')
        response = self.client.post('/api/v1/fault-diagnosis/predict/', {'dataset_id': merged.pk, 'algorithm': 'hier14',
                                    'parameters': {'input_mode': 'generic', 'window_size': 8, 'stride': 4}}, format='json')
        self.assertEqual(response.status_code, 200, response.json())
        result = response.json()['result']
        self.assertEqual(result['batch_alignment']['excluded_incomplete_rows'], 0)
        self.assertEqual(result['batch_alignment']['partially_observed_rows'], 11)
        self.assertGreater(result['skipped_signal_windows'], 0)
        self.assertEqual(set(result['input_adaptation']['input_signals']), {'pressure', 'temperature'})
        samples = self.client.get(f'/api/v1/datasets/{merged.pk}/samples/?limit=80').data
        self.assertEqual(len(samples['rows']), 80)
        self.assertEqual(samples['rows'][25]['temperature'], '')
        from phm.fault_replay import _ensure_dataset_events, _curve
        from phm.models import FaultEvent
        _ensure_dataset_events()
        event = FaultEvent.objects.get(diagnosis__dataset_id=merged.pk)
        curve = _curve(event, event.start_time, event.end_time)
        self.assertEqual(curve['series']['temperature'][25], [25.0, None])

    def test_metadata_shape_and_viewer_permissions(self):
        response = self.client.post('/api/v1/datasets/batch-import/', {
            'files': SimpleUploadedFile('a.csv', b'time,P\n0,1\n1,2\n'), 'metadata': '{"0": 1}'
        }, format='multipart')
        self.assertEqual(response.status_code, 400)
        self.client.force_authenticate(get_user_model().objects.create_user('batch-viewer'))
        self.assertEqual(self.client.post('/api/v1/datasets/batch-import/', {}).status_code, 403)

    def folder_upload(self, entries, **fields):
        return self.client.post('/api/v1/datasets/folder-import/', {
            'folder_name': '同批数据', **fields,
            'files': [SimpleUploadedFile(Path(path).name, content.encode()) for path, content in entries],
            'metadata': json.dumps({str(index): {'source_path': path} for index, (path, _) in enumerate(entries)})
        }, format='multipart')

    def test_selected_folder_is_one_ready_dataset_without_stamp_or_subfolder_grouping(self):
        result = self.folder_upload([
            ('同批数据/压力_20261014_190944.csv', 'time,P\n0,1\n1,2\n2,3\n'),
            ('同批数据/子目录/温度_20261111_120000.csv', 'time,temperature\n0,10\n1,20\n2,30\n'),
        ], name='001', system='推进系统', fault_type='正常基线')
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(Dataset.objects.count(), 1)
        self.assertEqual(result.data['name'], '001')
        self.assertEqual(result.data['system'], '推进系统')
        self.assertEqual(result.data['fault_type'], '正常基线')
        self.assertEqual(result.data['batch_role'], 'merged')
        self.assertEqual(result.data['batch_info']['source_count'], 2)
        self.assertEqual(result.data['batch_info']['identified_by'], 'selected_folder')
        self.assertNotIn('batches', result.data)
        listing = self.client.get('/api/v1/datasets/').data
        self.assertEqual([item['id'] for item in listing], [result.data['id']])
        samples = self.client.get(f'/api/v1/datasets/{result.data["id"]}/samples/').data
        self.assertEqual(set(samples['parameter_columns']), {'P', 'temperature'})

    def test_folder_default_name_and_repeated_import_create_separate_records(self):
        entries = [('同批数据/a.csv', 'time,P\n0,1\n1,2\n')]
        first = self.folder_upload(entries)
        second = self.folder_upload(entries, name='第二次导入')
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.data['name'], '同批数据')
        self.assertEqual(second.status_code, 201)
        self.assertEqual(second.data['name'], '第二次导入')
        self.assertNotEqual(first.data['id'], second.data['id'])
        self.assertEqual(Dataset.objects.count(), 2)

    def test_folder_accepts_disjoint_ranges_and_rejects_paths_outside_folder(self):
        result = self.folder_upload([
            ('同批数据/a.csv', 'time,P\n0,1\n1,2\n'),
            ('同批数据/b.csv', 'time,T\n10,3\n11,4\n'),
        ])
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(Dataset.objects.count(), 1)
        result = self.folder_upload([('其他文件夹/a.csv', 'time,P\n0,1\n1,2\n')])
        self.assertEqual(result.status_code, 400)
        self.assertEqual(Dataset.objects.count(), 1)

    def test_folder_import_requires_administrator(self):
        self.client.force_authenticate(get_user_model().objects.create_user('folder-viewer'))
        result = self.folder_upload([('同批数据/a.csv', 'time,P\n0,1\n1,2\n')])
        self.assertEqual(result.status_code, 403)
        self.assertEqual(Dataset.objects.count(), 0)
