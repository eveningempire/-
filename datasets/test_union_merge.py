from unittest.mock import patch
from django.test import TestCase

from .test_upload_cleaning import CleaningUploadTests
from .models import Dataset


class UnionMergeTests(TestCase):
    # Reuse the upload fixture without inheriting its regression cases.
    setUp = CleaningUploadTests.setUp
    folder = CleaningUploadTests.folder
    def test_disjoint_stage_data_detects_later_stage_change_through_existing_entry(self):
        first = ('time,pressure\n' + ''.join(f'{i},1\n' for i in range(80))).encode()
        second = ('time,temperature\n' + ''.join(f'{i+200},{10 if i<30 else 100}\n' for i in range(80))).encode()
        result = self.folder([('一级压力.txt', first), ('二级温度.txt', second)])
        self.assertEqual(result.status_code, 201, result.data)
        dataset = Dataset.objects.get()
        self.assertFalse(dataset.batch_info.get('stale'))
        response = self.client.post('/api/v1/fault-diagnosis/predict/', {
            'dataset_id': dataset.pk, 'algorithm': 'hier14',
            'parameters': {'input_mode': 'generic', 'window_size': 8, 'stride': 4}}, format='json')
        self.assertEqual(response.status_code, 200, response.json())
        output = response.json()['result']
        self.assertEqual(output['decision'], 'abnormal')
        self.assertEqual(set(output['input_adaptation']['input_signals']), {'pressure', 'temperature'})
        self.assertTrue(any(event['time_start'] >= 200 and 'temperature' in event['signals']
                            for event in output['detected_events']))
        self.assertTrue(all(not (window['time_start'] < 80 and window['time_end'] > 200)
                            for window in output['window_series']))
        selected = self.client.post('/api/v1/fault-diagnosis/predict/', {
            'dataset_id': dataset.pk, 'algorithm': 'hier14',
            'parameters': {'input_mode': 'generic', 'window_size': 8, 'stride': 4,
                           'signal_columns': ['pressure']}}, format='json')
        self.assertEqual(selected.status_code, 200, selected.json())
        self.assertEqual(selected.json()['result']['decision'], 'normal')

    def test_rebuild_upgrades_previous_not_aligned_record_without_reupload(self):
        from .batches import BatchAlignmentError
        with patch('datasets.batches.merge_batch', side_effect=BatchAlignmentError('old no overlap')):
            response = self.folder([('一级.txt', b'time,P\n0,1\n1,2\n2,3\n'),
                                    ('二级.txt', b'time,temperature\n10,1\n11,2\n12,3\n')])
        dataset = Dataset.objects.get()
        originals = [source['original_file'] for source in dataset.batch_info['sources']]
        self.assertTrue(dataset.batch_info['stale'])
        result = self.client.post(f'/api/v1/datasets/{dataset.pk}/rebuild-batch/')
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data['id'], response.data['id'])
        self.assertFalse(result.data['batch_info'].get('stale'))
        self.assertEqual(result.data['batch_info']['alignment'], 'linear_union_interval')
        dataset.refresh_from_db()
        self.assertEqual([source['original_file'] for source in dataset.batch_info['sources']], originals)
        self.assertEqual(result.data['batch_info']['import_summary']['accepted_files'], 2)

    def test_other_builtin_detectors_accept_disjoint_ranges_via_original_button(self):
        first = ('time,pressure\n' + ''.join(f'{i},{10 if i<30 else 1}\n' for i in range(120))).encode()
        second = ('time,temperature\n' + ''.join(f'{i+200},{10 if i<30 else 100}\n' for i in range(120))).encode()
        response = self.folder([('a.txt', first), ('b.txt', second)])
        for algorithm in ('pca_iforest', 'msfg_teams_rt'):
            with self.subTest(algorithm=algorithm):
                result = self.client.post('/api/v1/fault-diagnosis/predict/', {
                    'dataset_id': response.data['id'], 'algorithm': algorithm}, format='json')
                self.assertEqual(result.status_code, 200, result.json())
                self.assertEqual(len(result.json()['result']['source_results']), 2)
                self.assertFalse(result.json()['result']['source_errors'])
