import json
import tempfile
from pathlib import Path
import joblib
import numpy as np
from django.core.files.base import ContentFile
from django.test import Client, TestCase, override_settings
from datasets.models import Dataset
from phm.models import StructureNode
from simulation_demo.models import FaultWorkflowTask
from .inputs import COMPONENT_FEATURES, prepare


class TrainedRulIntegrationTests(TestCase):
    def test_health_main_ensemble_runs_from_dataset(self):
        rows = ["HI_norm"] + [str(.98 - index * .006) for index in range(100)]
        dataset = Dataset(name="trained-rul-test", source="test")
        dataset.file.save("trained-rul-test.csv", ContentFile(("\n".join(rows) + "\n").encode()), save=True)
        response = Client().post("/api/v1/rul/predict/", data=json.dumps({"dataset_id": dataset.id, "algorithm": "health_main_ensemble", "component_id": "14"}), content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertFalse(body["development_only"])
        self.assertIn("BiLSTM", body["model_predictions"])
        self.assertIsInstance(body["rul_value"], float)

    def test_batch_predict_keeps_each_dataset_result(self):
        datasets = []
        for offset in (0.0, 0.1):
            rows = ["HI_norm"] + [str(.98 - offset - index * .005) for index in range(60)]
            dataset = Dataset(name=f"batch-{offset}", source="test")
            dataset.file.save(f"batch-{offset}.csv", ContentFile(("\n".join(rows) + "\n").encode()), save=True)
            datasets.append(dataset)
        response = Client().post("/api/v1/rul/predict/", data=json.dumps({"dataset_ids": [item.pk for item in datasets], "algorithm": "health_main_ensemble", "component_id": "14"}), content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["success"], 2, body)
        self.assertEqual([item["dataset_id"] for item in body["results"]], [item.pk for item in datasets])
        self.assertEqual([item["result"]["current_hi"] for item in body["results"]], [.685, .585])


class SimulationRulInputTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings_override = override_settings(MEDIA_ROOT=self.directory.name)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.asset_root = Path(__file__).resolve().parent.parent / 'integrations' / 'algorithm_assets' / 'models' / 'life'

    def dataset(self, name, rows):
        dataset = Dataset(name=name, source='simulation')
        dataset.file.save(name + '.csv', ContentFile(('\n'.join(rows) + '\n').encode()), save=True)
        return dataset

    def derived(self, signal='P1', flag=0):
        return self.dataset('derived', [f'Time,{signal},FaultFlag'] +
                            [f'{index / 2},{0.95 - index * .0005},{flag}' for index in range(129)])

    def register_pair(self, raw, derived):
        FaultWorkflowTask.objects.create(name='pair', mode='offline', subsystem='动力', fault_mode='无故障',
                                         simulation_backend='simulink', status='completed', dataset_id=raw.pk,
                                         simulation_output={'datasets': [
                                             {'dataset_id': raw.pk, 'path': raw.file.name, 'component': '原始状态量'},
                                             {'dataset_id': derived.pk, 'path': derived.file.name, 'component': '派生参数'},
                                         ]})

    def post(self, **payload):
        return Client().post('/api/v1/rul/predict/', data=json.dumps(payload), content_type='application/json')

    def test_derived_csv_runs_full_model_with_real_time_alignment(self):
        dataset = self.derived()
        response = self.post(dataset_id=dataset.pk, algorithm='health_main_ensemble', component_id='1')
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result['hi_source']['method'], 'trained_pca')
        self.assertEqual(result['hi_source']['input_signal'], 'P1')
        self.assertEqual(result['hi_times'], list(range(1, 65)))
        self.assertEqual(result['rul_times'], list(range(51, 65)))
        self.assertEqual(len(result['ensemble_rul']['RF']), 14)
        self.assertEqual(result['unit'], 's')
        self.assertTrue(result['development_only'])
        self.assertFalse(result['threshold_used_by_model'])

    def test_training_feature_order_uses_frozen_scaler_and_pca(self):
        dataset = self.derived()
        asset_dir = self.asset_root / '1'
        prepared = prepare(dataset, '1', asset_dir)
        first_window = np.array([.95 - index * .0005 for index in range(4)])
        independent_features = [[first_window.min(), first_window.mean(),
                                 np.sqrt(np.mean(first_window ** 2)), first_window.max()]]
        scaler, pca = joblib.load(asset_dir / 'scaler.pkl'), joblib.load(asset_dir / 'pca.pkl')
        meta = json.loads((asset_dir / 'hi_meta.json').read_text())
        expected = (pca.transform(scaler.transform(independent_features)).ravel()[0] - meta['global_min']) / (
            meta['global_max'] - meta['global_min'] + 1e-8)
        self.assertAlmostEqual(prepared['values'][0], np.clip(expected, 0, 1))
        self.assertEqual(prepared['source']['feature_order'], list(COMPONENT_FEATURES[1]))

    def test_fault_labels_do_not_change_hi_features(self):
        normal = self.derived(flag=0)
        fault = self.derived(flag=1)
        left = prepare(normal, '1', self.asset_root / '1')
        right = prepare(fault, '1', self.asset_root / '1')
        self.assertEqual(left['values'], right['values'])
        self.assertEqual(left['times'], right['times'])

    def test_registered_raw_and_derived_have_identical_hi(self):
        derived = self.derived()
        raw = self.dataset('raw', ['Time,S1,FaultFlag'] + [f'{index / 2},12345,1' for index in range(129)])
        self.register_pair(raw, derived)
        left = prepare(raw, '1', self.asset_root / '1')
        right = prepare(derived, '1', self.asset_root / '1')
        self.assertEqual(left['values'], right['values'])
        self.assertTrue(left['source']['paired_dataset'])
        self.assertEqual(left['source']['source_dataset_id'], derived.pk)

    def test_pair_with_different_time_axis_is_rejected(self):
        derived = self.derived()
        raw = self.dataset('raw', ['Time,S1'] + [f'{index / 2 + .1},1' for index in range(129)])
        self.register_pair(raw, derived)
        response = self.post(dataset_id=raw.pk, algorithm='health_main_ensemble', component_id='1')
        self.assertEqual(response.status_code, 400)
        self.assertIn('时间轴不一致', response.json()['message'])

    def test_paired_source_pbs_must_match_selected_model(self):
        derived = self.derived()
        raw = self.dataset('raw', ['Time,S1'] + [f'{index / 2},1' for index in range(129)])
        self.register_pair(raw, derived)
        expected = StructureNode.objects.create(node_key='rul-pump', pbs_code='rul-pump', name='液氧泵')
        conflicting = StructureNode.objects.create(node_key='rul-rudder', pbs_code='rul-rudder', name='栅格舵')
        derived.structure_node = conflicting
        derived.save(update_fields=['structure_node'])
        for raw_node in (None, expected):
            raw.structure_node = raw_node
            raw.save(update_fields=['structure_node'])
            for algorithm in ('health_main_ensemble', 'hi_linear'):
                with self.subTest(raw_node=raw_node, algorithm=algorithm):
                    response = self.post(dataset_id=raw.pk, algorithm=algorithm, component_id='1')
                    self.assertEqual(response.status_code, 400)
                    self.assertIn('配套派生数据集已关联 PBS 部件', response.json()['message'])
        derived.structure_node = expected
        derived.save(update_fields=['structure_node'])
        response = self.post(dataset_id=raw.pk, algorithm='hi_linear', component_id='1')
        self.assertEqual(response.status_code, 200, response.content)

    def test_unregistered_raw_is_not_guessed_from_name(self):
        self.derived()
        raw = self.dataset('raw', ['Time,S1'] + [f'{index / 2},1' for index in range(129)])
        response = self.post(dataset_id=raw.pk, algorithm='health_main_ensemble', component_id='1', input_mode='strict')
        self.assertEqual(response.status_code, 400)
        self.assertIn('同次仿真', response.json()['message'])

    def test_short_time_span_fails_even_with_many_rows(self):
        dataset = self.dataset('short', ['Time,P1'] + [f'{index / 100},.9' for index in range(1000)])
        response = self.post(dataset_id=dataset.pk, algorithm='health_main_ensemble', component_id='1')
        self.assertEqual(response.status_code, 400)
        self.assertIn('51 个 HI 窗口', response.json()['message'])

    def test_special_signal_reversal_and_domain_clipping_are_recorded(self):
        dataset = self.derived(signal='P5')
        prepared = prepare(dataset, '5', self.asset_root / '5')
        self.assertTrue(prepared['source']['reversed'])
        self.assertEqual(prepared['source']['feature_order'], ['rms', 'mean', 'max', 'min'])
        extreme = self.dataset('extreme', ['Time,P1'] + [f'{index / 2},1000' for index in range(129)])
        result = prepare(extreme, '1', self.asset_root / '1')
        self.assertEqual(result['source']['clipped_fraction'], 1.0)
        self.assertTrue(all(0 <= value <= 1 for value in result['values']))

    def test_provided_hi_alias_is_kept_and_invalid_hi_is_rejected(self):
        valid = self.dataset('health', ['Time,health'] + [f'{index},.9' for index in range(60)])
        response = self.post(dataset_id=valid.pk, algorithm='health_main_ensemble', component_id='1')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['hi_source']['method'], 'provided_hi')
        invalid = self.dataset('bad-hi', ['HI_norm', '1.1', '.9', '.8'])
        response = self.post(dataset_id=invalid.pk, algorithm='hi_linear', component_id='1')
        self.assertEqual(response.status_code, 400)
        self.assertIn('0 到 1', response.json()['message'])

    def test_linear_trend_uses_seconds_and_batch_preserves_failures(self):
        valid = self.dataset('health', ['Time,HI_norm', '10,.9', '12,.8', '14,.7'])
        response = self.post(dataset_id=valid.pk, algorithm='hi_linear', component_id='1', threshold=.2)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['unit'], 's')
        self.assertAlmostEqual(response.json()['rul_value'], 10.0)
        invalid = self.dataset('bad', ['Time,P2', '1,.9', '2,.8'])
        response = self.post(dataset_ids=[valid.pk, invalid.pk], algorithm='hi_linear', component_id='1')
        self.assertEqual(response.json()['success'], 1)
        self.assertEqual(response.json()['failed'], 1)

    def test_model_selection_must_include_required_parameter(self):
        response = self.post(dataset_id=self.derived().pk, algorithm='health_main_ensemble', component_id='10')
        self.assertEqual(response.status_code, 400)
        self.assertIn('P9', response.json()['message'])

    def test_invalid_thresholds_are_rejected_before_inference(self):
        dataset = self.derived()
        for threshold in (float('nan'), float('inf'), 0, 1):
            with self.subTest(threshold=threshold):
                response = self.post(dataset_id=dataset.pk, algorithm='health_main_ensemble',
                                     component_id='1', threshold=threshold)
                self.assertEqual(response.status_code, 400)
                self.assertIn('有限数值', response.json()['message'])


class GenericRulInputTests(TestCase):
    setUp = SimulationRulInputTests.setUp
    dataset = SimulationRulInputTests.dataset
    post = SimulationRulInputTests.post

    def merged(self, rows):
        dataset = self.dataset('merged-recorders', rows)
        dataset.batch_role = 'merged'
        dataset.batch_info = {'gap_value_count': 10, 'signals': {'x': {}, 'y': {}}}
        dataset.save()
        return dataset

    def test_merged_gaps_use_each_signals_observations_and_reset_filter(self):
        dataset = self.merged(['Time,x,y,FaultFlag,RUL'] +
                              [f'{i-40},{10 if i<20 else ""},{"" if i<20 else 30},1,0'
                               for i in range(40)])
        result = self.post(dataset_id=dataset.pk).json()
        self.assertEqual(result['status'], 'success', result)
        source = result['hi_source']
        self.assertEqual(source['gap_policy'], 'per_signal_observed_segments')
        self.assertEqual(source['input_signals'], ['x', 'y'])
        self.assertEqual(source['missing_value_count'], 40)
        self.assertEqual(source['observed_parameter_counts'], [1]*40)
        self.assertEqual(source['per_signal_baselines']['y']['time_start'], -20)
        self.assertEqual(source['trend_start_index'], 20)
        self.assertEqual(source['trend_time_range'], [-20, -1])
        self.assertEqual(result['hi_sequence'], [1.]*40)
        self.assertEqual(result['fitted'][:20], [None]*20)
        self.assertIsNone(result['rul_value'])

    def test_short_latest_coverage_returns_trend_without_invented_rul(self):
        dataset = self.merged(['Time,x,y'] + [f'{i},10,{30 if i<39 else ""}' for i in range(40)])
        result = self.post(dataset_id=dataset.pk).json()
        self.assertEqual(result['status'], 'success', result)
        self.assertEqual(result['hi_source']['trend_sample_count'], 1)
        self.assertIsNone(result['rul_value'])
        self.assertIn('不足3个', result['estimate_unavailable_reason'])
        self.assertFalse(result['forecast'])
        self.assertEqual(result['current_hi'], 1.)

    def test_sparse_smoothing_does_not_use_values_across_missing_segment(self):
        dataset = self.merged(['Time,x,y'] +
                              [f'{i},{10 if i<10 else "" if i<20 else 100},20' for i in range(40)])
        result = self.post(dataset_id=dataset.pk).json()
        self.assertEqual(result['status'], 'success', result)
        self.assertLess(result['hi_sequence'][20], .01)
        self.assertEqual(result['hi_source']['observed_parameter_counts'][15], 1)

    def test_all_unobserved_rows_are_excluded_without_extending_time(self):
        dataset = self.merged(['Time,x,y'] +
                              [f'{i},{10 if i<20 else ""},{20 if i<20 else ""}' for i in range(40)])
        result = self.post(dataset_id=dataset.pk).json()
        self.assertEqual(result['status'], 'success', result)
        self.assertEqual(result['hi_times'][-1], 19)
        self.assertEqual(result['hi_source']['excluded_unobserved_rows'], 20)

    def test_merged_infinity_invalid_text_and_stale_data_remain_errors(self):
        for bad in ('inf', 'bad-text'):
            dataset = self.merged(['Time,x,y'] + [f'{i},{bad if i==10 else 10},20' for i in range(40)])
            self.assertEqual(self.post(dataset_id=dataset.pk).status_code, 400)
        dataset.batch_info['stale'] = True
        dataset.save()
        self.assertIn('重新合并', self.post(dataset_id=dataset.pk).json()['message'])

    def test_single_parameter_negative_time_runs_without_component_mapping(self):
        dataset = self.dataset('pressure', ['t(s),pressure(MPa),FaultFlag'] +
                               [f'{i-60},{10 + max(i-20, 0)*.003},1' for i in range(100)])
        result = self.post(dataset_id=dataset.pk).json()
        self.assertEqual(result['status'], 'success', result)
        self.assertEqual(result['prediction_mode'], 'generic_trend')
        self.assertFalse(result['trained_model_used'])
        self.assertEqual(result['hi_times'][0], -60)
        self.assertEqual(result['hi_source']['input_signals'], ['pressure(MPa)'])
        self.assertEqual(result['unit'], 's')
        self.assertNotIn('ensemble_rul', result)

    def test_constant_parameter_has_no_invented_failure_time(self):
        dataset = self.dataset('stable', ['Time,temperature'] + [f'{i-80},25' for i in range(80)])
        result = self.post(dataset_id=dataset.pk).json()
        self.assertEqual(result['status'], 'success', result)
        self.assertIsNone(result['rul_value'])
        self.assertEqual(result['current_hi'], 1)

    def test_translation_of_time_and_truth_labels_do_not_change_prediction(self):
        a = self.dataset('a', ['t(s),x,y,FaultFlag,RUL'] +
                         [f'{i-60},{2+i*.001},{30+i*.02},0,100' for i in range(80)])
        b = self.dataset('b', ['t(s),x,y,FaultFlag,RUL'] +
                         [f'{i+100},{2+i*.001},{30+i*.02},1,0' for i in range(80)])
        left, right = self.post(dataset_id=a.pk).json(), self.post(dataset_id=b.pk).json()
        self.assertEqual(left['hi_sequence'], right['hi_sequence'])
        self.assertEqual(left['rul_value'], right['rul_value'])
        self.assertEqual(left['hi_source']['input_signals'], ['x', 'y'])

    def test_raw_whitespace_txt_runs_and_preserves_millisecond_units(self):
        dataset = Dataset(name='recorder', source='offline')
        text = 't(ms) pressure(MPa)\n' + ''.join(f'{i*100-5000} {10+i*.001}\n' for i in range(100))
        dataset.file.save('recorder.txt', ContentFile(text.encode()), save=True)
        response = self.post(dataset_id=dataset.pk)
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result['hi_source']['time_origin'], -5)
        self.assertEqual(result['hi_source']['time_scale_to_seconds'], .001)

    def test_gbk_temperature_export_runs_through_upload_and_prediction(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from datasets.batch_processing import normalize_text_upload
        text = 't(s) temperature(℃)\n' + ''.join(f'{i-30} {20+i*.01}\n' for i in range(60))
        normalized, name = normalize_text_upload(SimpleUploadedFile('temperature.txt', text.encode('gbk')))
        dataset = Dataset(name='temperature', source='offline')
        dataset.file.save(name, normalized, save=True)
        response = self.post(dataset_id=dataset.pk)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['hi_source']['input_signals'], ['temperature(℃)'])

    def test_duplicate_backwards_nan_and_missing_times_are_rejected(self):
        for rows in ([f'{i//2},1' for i in range(20)],
                     [f'{20-i},1' for i in range(20)],
                     [f'{i},{"nan" if i==8 else 1}' for i in range(20)]):
            dataset = self.dataset('invalid', ['Time,x'] + rows)
            self.assertEqual(self.post(dataset_id=dataset.pk).status_code, 400)
        dataset = self.dataset('no-time', ['x,y'] + ['1,2']*20)
        self.assertEqual(self.post(dataset_id=dataset.pk).status_code, 400)

    def test_batch_generic_success_and_bad_file_are_isolated(self):
        a = self.dataset('a', ['Time,x'] + [f'{i-40},5' for i in range(30)])
        b = self.dataset('b', ['Time,x,y'] + [f'{i+100},1,2' for i in range(30)])
        bad = self.dataset('bad', ['Time,x', '0,1'])
        result = self.post(dataset_ids=[a.pk, b.pk, bad.pk]).json()
        self.assertEqual((result['success'], result['failed']), (2, 1))
        self.assertEqual([r['dataset_id'] for r in result['results']], [a.pk,b.pk,bad.pk])

    def test_strict_mode_still_rejects_unmapped_raw_parameters(self):
        dataset = self.dataset('raw', ['Time,x'] + [f'{i},1' for i in range(60)])
        self.assertEqual(self.post(dataset_id=dataset.pk, input_mode='strict').status_code, 400)
