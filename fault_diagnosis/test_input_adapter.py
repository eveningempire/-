import json
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from datasets.models import Dataset
from .input_adapter import RAW_COLUMNS, predict_hier14


class AdaptiveDiagnosisTests(TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.settings = override_settings(MEDIA_ROOT=self.folder.name)
        self.settings.enable()
        self.addCleanup(self.settings.disable)

    def create(self, values=None, shift=0, suffix='.csv', labels=0):
        if values is None:
            values = np.r_[np.ones(30)*10, np.ones(90)*20]
        frame = pd.DataFrame({'t(ms)': (np.arange(len(values))-60+shift)*1000,
                              '压力(MPa)': values, 'FaultFlag': labels, 'RUL': 123, 'label': 14})
        dataset = Dataset(name='适配测试', source='offline')
        text = frame.to_csv(index=False, sep='\t' if suffix != '.csv' else ',')
        dataset.file.save('input'+suffix, SimpleUploadedFile('input'+suffix, text.encode('gb18030')), save=True)
        return dataset

    def run_one(self, dataset, **parameters):
        response = self.client.post('/api/v1/fault-diagnosis/predict/',
                                    data=json.dumps({'dataset_id': dataset.pk, 'algorithm': 'hier14', 'parameters': parameters}),
                                    content_type='application/json')
        return response

    def test_sparse_negative_time_flags_are_not_features_and_events_have_scores(self):
        result = self.run_one(self.create()).json()['result']
        self.assertFalse(result['trained_model_used'])
        self.assertEqual(result['prediction_mode'], 'generic_anomaly')
        self.assertEqual(result['input_adaptation']['time_range'], [-60., 59.])
        self.assertEqual(result['input_adaptation']['input_signals'], ['压力(MPa)'])
        self.assertEqual(result['decision'], 'abnormal')
        self.assertGreater(result['event_summary']['event_count'], 0)
        self.assertIsNone(result['detected_events'][0]['max_confidence'])
        self.assertEqual(result['detected_events'][0]['signals'], ['压力(MPa)'])
        self.assertFalse(result['class_probs'])

    def test_constant_record_is_normal_without_fake_confidence(self):
        result = self.run_one(self.create(np.ones(8))).json()['result']
        self.assertEqual(result['decision'], 'normal')
        self.assertIsNone(result['global_confidence'])
        self.assertEqual(result['event_summary']['event_count'], 0)
        self.assertEqual(result['window_series'][0]['anomaly_score'], 0)

    def test_labels_and_absolute_time_origin_do_not_change_scores(self):
        first = self.run_one(self.create()).json()['result']
        other = self.run_one(self.create(shift=400, labels=1)).json()['result']
        self.assertEqual(first['decision'], other['decision'])
        self.assertEqual([w['anomaly_score'] for w in first['window_series']],
                         [w['anomaly_score'] for w in other['window_series']])
        self.assertEqual(other['window_series'][0]['time_start']-first['window_series'][0]['time_start'], 400)

    def test_user_threshold_window_and_selected_channel_control_detection(self):
        dataset = self.create(np.r_[np.ones(30)*10, np.ones(90)*12])
        first = self.run_one(dataset, window_size=10, stride=5, threshold=3).json()['result']
        second = self.run_one(dataset, window_size=20, stride=10, threshold=50).json()['result']
        self.assertEqual(first['decision'], 'abnormal')
        self.assertEqual(second['decision'], 'normal')

    def test_gbk_txt_and_data_and_multipart_are_supported(self):
        for suffix in ['.txt', '.data']:
            dataset = self.create(suffix=suffix)
            response = self.run_one(dataset)
            self.assertEqual(response.status_code, 200, response.content)
            with open(dataset.file.path, 'rb') as handle:
                upload = SimpleUploadedFile('input'+suffix, handle.read())
            response = self.client.post('/api/v1/fault-diagnosis/predict/', {'file': upload, 'parameters': '{"input_mode":"generic"}'})
            self.assertEqual(response.status_code, 200, response.content)

    def test_strict_rejects_missing_columns_without_loading_model(self):
        with patch('fault_diagnosis.service.DiagnosisService.instance') as service:
            response = self.run_one(self.create(), input_mode='strict')
        self.assertNotEqual(response.status_code, 200)
        self.assertIn('Hier14 固定模型缺少字段', response.json()['error'])
        service.assert_not_called()

    def test_complete_mapped_data_calls_trained_model_and_preserves_time(self):
        path = Path(self.folder.name) / 'mapped.csv'
        frame = pd.DataFrame({f'channel{i}': np.ones(12)*i for i in range(len(RAW_COLUMNS))})
        frame.insert(0, 'timestamp', np.arange(12)-30)
        frame.to_csv(path, index=False)
        mapping = dict(zip(RAW_COLUMNS, [f'channel{i}' for i in range(len(RAW_COLUMNS))]))
        model = Mock()
        captured = []
        model.predict.side_effect = lambda path: captured.append(pd.read_csv(path)) or {'pred_name': '正常'}
        with patch('fault_diagnosis.service.DiagnosisService.instance', return_value=model):
            result = predict_hier14(path, {'column_mapping': mapping})
        self.assertTrue(result['trained_model_used'])
        self.assertEqual(list(captured[0]), ['Time']+RAW_COLUMNS)
        self.assertEqual(captured[0]['Time'][0], -30)
        self.assertFalse(result['input_adaptation']['missing_model_columns'])
        model.predict.side_effect = RuntimeError('missing weights')
        with patch('fault_diagnosis.service.DiagnosisService.instance', return_value=model):
            with self.assertRaisesRegex(RuntimeError, 'missing weights'):
                predict_hier14(path, {'column_mapping': mapping})

    def test_bad_parameters_labels_and_duplicate_mappings_rejected(self):
        dataset = self.create()
        for options in [{'threshold': float('nan')}, {'window_size': 2, 'stride': 3},
                        {'baseline_fraction': .8}, {'signal_columns': ['FaultFlag']},
                        {'signal_columns': ['RUL']}, {'column_mapping': {'S1': 'FaultFlag'}},
                        {'column_mapping': {'S1': '压力(MPa)', 'S2': '压力(MPa)'}}]:
            response = self.run_one(dataset, **options)
            self.assertNotEqual(response.status_code, 200, options)

    def test_invalid_values_duplicate_times_and_absent_time_rejected(self):
        for text in ['time,p\n-3,1\n-2,2\n-2,3\n-1,4\n0,5\n1,6\n2,7\n3,8',
                     'time,p\n-3,1\n-2,2\n-1,3\n0,nan\n1,5\n2,6\n3,7\n4,8',
                     'p\n1\n2\n3\n4\n5\n6\n7\n8']:
            dataset = Dataset(name='坏输入')
            dataset.file.save('bad.csv', SimpleUploadedFile('bad.csv', text.encode()), save=True)
            self.assertNotEqual(self.run_one(dataset).status_code, 200)

    def test_batch_isolation_and_contract(self):
        normal, abnormal = self.create(np.ones(100)), self.create()
        response = self.client.post('/api/v1/fault-diagnosis/batch-predict/',
                                    data=json.dumps({'dataset_ids': [normal.pk, abnormal.pk, 999999], 'parameters': {'threshold': 3}}),
                                    content_type='application/json')
        body = response.json()
        self.assertEqual((body['success'], body['failed']), (2, 1))
        self.assertEqual([row['result']['decision'] for row in body['results'][:2]], ['normal', 'abnormal'])
        contract = self.client.get('/api/v1/fault-diagnosis/input-contract/', {'dataset_id': normal.pk}).json()
        self.assertEqual(contract['required_model_columns'], RAW_COLUMNS)
        self.assertEqual(contract['parameter_columns'], ['压力(MPa)'])

    def test_contract_reads_headers_without_loading_full_csv(self):
        dataset = self.create()
        with patch('fault_diagnosis.input_adapter.read_frame', side_effect=AssertionError('full read')):
            response = self.client.get('/api/v1/fault-diagnosis/input-contract/', {'dataset_id': dataset.pk})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['parameter_columns'], ['压力(MPa)'])
        from .input_adapter import read_columns
        for text in ('time,x,x\n0,1,2\n', 'time,\n0,1\n', 'time,x\n'):
            path = Path(self.folder.name) / 'bad-header.csv'
            path.write_text(text, encoding='utf-8-sig')
            with self.assertRaises(ValueError):
                read_columns(path)

    def test_two_parameter_selection_can_exclude_deviating_signal(self):
        dataset = self.create()
        frame = pd.read_csv(dataset.file.path, encoding='gb18030')
        frame['稳定温度'] = 25.
        frame.to_csv(dataset.file.path, index=False, encoding='utf-8-sig')
        all_signals = self.run_one(dataset).json()['result']
        selected = self.run_one(dataset, signal_columns=['稳定温度']).json()['result']
        self.assertEqual(len(all_signals['input_adaptation']['input_signals']), 2)
        self.assertEqual(selected['decision'], 'normal')

    def test_registered_builtin_api_uses_same_adaptation_and_parameters(self):
        from django.contrib.auth import get_user_model
        admin = get_user_model().objects.create_user('adapter-admin', is_staff=True)
        self.client.force_login(admin)
        dataset = self.create(suffix='.txt')
        response = self.client.post('/api/v1/integrations/algorithm-assets/algorithms/hier14/run/',
                                    data=json.dumps({'dataset_id': dataset.pk, 'parameters': {'input_mode': 'generic', 'threshold': 5}}),
                                    content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()['result']['trained_model_used'])
        self.assertEqual(response.json()['result']['anomaly_threshold'], 5)
