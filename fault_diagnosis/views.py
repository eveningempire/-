from __future__ import annotations

import json
import tempfile
from pathlib import Path

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from .service import DiagnosisService
from .route_algorithms import msfg_teams_rt, pca_iforest
from .msfg_teams_pvalues import msfg_teams_pvalues, resolve_p_values_path


def _quality_for_csv(csv_path):
    """Attach a bounded quality report before an algorithm is allowed to decide."""
    from datasets.batch_processing import inspect_file
    report = inspect_file(csv_path)
    if report['row_count'] == 0 or not report['numeric_parameter_columns']:
        raise ValueError('数据质量不合格:文件为空或没有可用数值信号')
    return report


def _standardize_result(result, quality):
    label = result.get('aggregate_pred_name') or result.get('pred_name') or '未知'
    aggregate_probs = result.get('aggregate_class_probs') or result.get('class_probs') or []
    aggregate_confidence = next((item.get('prob') for item in aggregate_probs if item.get('name') == label), None)
    confidence = aggregate_confidence if aggregate_confidence is not None else result.get('confidence')
    result['global_diagnosis'] = label
    result['global_confidence'] = None if confidence is None else float(confidence)
    generic = result.get('prediction_mode') == 'generic_anomaly'
    if generic:
        decision = result['decision']
    elif label in {'正常', '正常状态'}:
        decision = 'normal'
    elif label in {'未知', '不确定', '诊断不确定'} or confidence is not None and float(confidence) < 0.55:
        decision = 'uncertain'
    else:
        decision = 'abnormal'
    result['decision'] = decision
    result['decision_label'] = {'normal': '正常', 'abnormal': '异常', 'uncertain': '诊断不确定'}[decision]
    result['decision_rule'] = ('参考段之外任一窗口的平均绝对稳健Z值超过配置阈值时判为偏离；不输出故障类别或概率'
                               if generic else '按算法输出类别与置信度判定;置信度低于 0.55 时标记为诊断不确定')
    events = []
    active = None
    previous_index = None
    for index, window in enumerate(result.get('window_series', [])):
        name = window.get('pred_name')
        probability = window.get('confidence')
        alerted = window.get('is_anomaly', False) if generic else name not in {None, '正常', '正常状态', '未知', '不确定', '诊断不确定'} and probability is not None and float(probability) >= .55
        if not alerted:
            active = None
            continue
        start, end = window['time_start'], window['time_end']
        if active and active['fault'] == name and previous_index == index-1 and (not generic or start <= active['time_end'] + 5 * result.get('sample_dt', 0)):
            active['time_end'] = end
            active['window_count'] += 1
            if probability is not None:
                active['max_confidence'] = max(active['max_confidence'], probability)
            if generic:
                active['max_score'] = max(active['max_score'], window['anomaly_score'])
                active['signals'] = sorted(set(active['signals']) | set(window['anomalous_signals']))
        else:
            active = {'fault': name, 'time_start': start, 'time_end': end,
                      'window_count': 1, 'max_confidence': probability}
            if generic:
                active.update({'max_score': window['anomaly_score'], 'signals': window['anomalous_signals']})
            events.append(active)
        previous_index = index
    result['detected_events'] = events
    result['event_summary'] = {'event_count': len(events), 'abnormal_windows': sum(event['window_count'] for event in events),
                               'source': 'relative_baseline_windows' if generic else 'model_window_predictions',
                               'confidence_threshold': None if generic else .55}
    result['data_quality'] = {key: quality[key] for key in ('row_count', 'columns', 'numeric_columns', 'parameter_columns', 'numeric_parameter_columns', 'time_column', 'fault_flag_column', 'column_roles', 'time_summary', 'fault_label_summary', 'missing_value_count', 'invalid_value_count', 'quality_status', 'quality_message')}
    return result


def status(request):
    service = DiagnosisService.instance()
    return JsonResponse({"ok": True, "available": service.available, "model": "Hier14", "source": str(service.predictor_path), "error": service.error})


def input_contract(request):
    from .input_adapter import RAW_COLUMNS, DEFAULTS
    result = {'ok': True, 'required_model_columns': RAW_COLUMNS, 'defaults': DEFAULTS,
              'mapping_note': '模型字段 → 实际测点；仅用于同义测点，须核对物理含义和单位。'}
    if request.GET.get('dataset_id'):
        from datasets.models import Dataset
        from datasets.schema import column_roles
        from .input_adapter import read_columns, EXCLUDED
        from datasets.schema import normalized_column
        try:
            from datasets.batches import input_path
            dataset = Dataset.objects.get(pk=request.GET['dataset_id'])
            columns = read_columns(input_path(dataset, request.GET.get('source_id')))
            result.update({'columns': columns, **column_roles(columns)})
            result['parameter_columns'] = [c for c in result['parameter_columns'] if normalized_column(c) not in EXCLUDED]
        except (Dataset.DoesNotExist, ValueError, OSError) as exc:
            return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
    return JsonResponse(result)


def diagnose(algorithm, path, dataset=None, parameters=None, source_id=None):
    if source_id:
        from copy import copy
        from datasets.batches import input_path, source_entry
        source = source_entry(dataset, source_id)
        nested = copy(dataset)
        nested.batch_role, nested.batch_info = '', {}
        nested.name = source['name']
        result = diagnose(algorithm, input_path(dataset, source_id), nested, parameters)
        result['batch_source'] = {'dataset_id': dataset.pk, 'source_id': source_id, 'name': source['name']}
        return result
    if dataset is not None and dataset.batch_role == 'merged' and dataset.batch_info.get('stale'):
        raise ValueError('批次原始文件已变化，请先在数据管理中重新合并')
    if (dataset is not None and dataset.batch_role == 'merged' and
            dataset.batch_info.get('alignment') == 'linear_union_interval' and
            dataset.batch_info.get('gap_value_count') and algorithm in {'pca_iforest', 'msfg_teams_rt'}):
        return _diagnose_recorded_sources(algorithm, dataset, parameters)
    if algorithm == 'hier14':
        from .input_adapter import normalized_input
        with normalized_input(path) as (_, normalized):
            options = {'input_mode': 'auto', **(parameters or {})}
            quality = _quality_for_csv(normalized)
            alignment = None
            if dataset is not None and dataset.batch_role == 'merged' and dataset.batch_info.get('gap_value_count'):
                from .input_adapter import read_frame, adapt, config
                import numpy as np
                import pandas as pd
                frame = read_frame(normalized)
                _, time_column, _, missing = adapt(frame, config(options))
                if options['input_mode'] != 'strict' and (missing or options['input_mode'] == 'generic'):
                    signals = options.get('signal_columns') or [name for name in frame if name != time_column and name in dataset.batch_info['signals']]
                    if any(name not in dataset.batch_info['signals'] for name in signals):
                        raise ValueError('所选检测参数不存在或属于时间/标签字段')
                    values = frame[signals].apply(pd.to_numeric, errors='coerce').to_numpy(dtype=float)
                    valid = np.isfinite(values)
                    alignment = {'original_rows': len(frame), 'excluded_incomplete_rows': int((~valid.any(axis=1)).sum()),
                                 'partially_observed_rows': int((valid.any(axis=1) & ~valid.all(axis=1)).sum()),
                                 'detection_rows': int(valid.any(axis=1).sum()), 'gap_policy': 'per_signal_valid_windows'}
                    options['_allow_missing'] = True
                    options['_max_time_gap'] = 5 * dataset.batch_info['sample_period']
            result = _standardize_result(_run_algorithm(algorithm, normalized, dataset, options), quality)
            if alignment:
                result['batch_alignment'] = alignment
            return result
    diag_path = Path(path)
    if algorithm == 'msfg_teams_rt':
        try: diag_path = resolve_p_values_path(diag_path, dataset)
        except ValueError: pass
    return _standardize_result(_run_algorithm(algorithm, path, dataset, parameters), _quality_for_csv(diag_path))


def _diagnose_recorded_sources(algorithm, dataset, parameters):
    """Use the same button for algorithms whose matrix requires complete rows."""
    from copy import copy
    from datasets.batches import input_path
    outputs, failures, events, evidence, windows = [], [], [], [], []
    for source in dataset.batch_info['sources']:
        try:
            nested = copy(dataset)
            nested.batch_role, nested.batch_info = '', {}
            nested.name = source['name']
            result = diagnose(algorithm, input_path(dataset, source['source_id']), nested, parameters)
            reference = {'source_id': source['source_id'], 'source_name': source['name']}
            outputs.append({**reference, 'decision': result['decision'],
                            'global_diagnosis': result['global_diagnosis'], 'n_windows': result['n_windows'],
                            'model_mode': result.get('model_mode')})
            events.extend({**item, **reference} for item in result.get('detected_events', []))
            evidence.extend({**item, **reference} for item in result.get('evidence', []))
            windows.extend({**item, **reference} for item in result.get('window_series', []))
        except (ValueError, OSError, RuntimeError) as exc:
            failures.append({'source_id': source['source_id'], 'source_name': source['name'], 'error': str(exc)})
    if not outputs:
        raise ValueError('各文件均未满足该算法输入要求：' + '；'.join(item['error'] for item in failures[:3]))
    abnormal = any(item['decision'] == 'abnormal' for item in outputs)
    uncertain = failures or any(item['decision'] == 'uncertain' for item in outputs)
    decision = 'abnormal' if abnormal else 'uncertain' if uncertain else 'normal'
    label = '参数异常' if abnormal else '诊断不确定' if uncertain else '正常'
    result = _standardize_result({
        'algorithm': 'PCA–iForest' if algorithm == 'pca_iforest' else 'MSFG + TEAMS-RT',
        'requested_algorithm': algorithm, 'model_mode': 'independent-source-windows',
        'pred_name': label, 'aggregate_pred_name': label, 'confidence': None,
        'n_windows': sum(item['n_windows'] for item in outputs), 'seq_len': None, 'window_stride': None,
        'sample_dt': None, 'class_probs': [], 'aggregate_class_probs': [],
        'window_series': sorted(windows, key=lambda item: (item['time_start'], item['source_id'])),
        'evidence': evidence, 'source_results': outputs, 'source_errors': failures,
        'input_note': '文件已合并；各原始文件按自身时间轴运行所选算法，汇总结果，不填充缺测数据。',
    }, _quality_for_csv(dataset.file.path))
    result.update(decision=decision, decision_label={'normal': '正常', 'abnormal': '异常', 'uncertain': '诊断不确定'}[decision],
                  decision_rule='分别运行各文件；任一文件异常则汇总为异常，有失败或不确定且无异常则汇总为诊断不确定。',
                  detected_events=sorted(events, key=lambda item: (item['time_start'], item['source_id'])),
                  event_summary={'event_count': len(events), 'abnormal_windows': sum(item['window_count'] for item in events),
                                 'source': 'independent_source_windows', 'confidence_threshold': .55})
    return result


@csrf_exempt
def predict(request):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "仅支持 POST"}, status=405)
    algorithm = "unknown"
    try:
        algorithm = request.POST.get("algorithm", "hier14") if request.FILES.get("file") else None
        if request.FILES.get("file"):
            uploaded = request.FILES["file"]
            if Path(uploaded.name).suffix.lower() not in {'.csv', '.txt', '.data'}:
                return JsonResponse({"ok": False, "error": "支持 CSV、TXT、DATA 文件"}, status=400)
            parameters = json.loads(request.POST.get('parameters', '{}'))
            with tempfile.NamedTemporaryFile(suffix=Path(uploaded.name).suffix, delete=False) as tmp:
                for chunk in uploaded.chunks():
                    tmp.write(chunk)
                csv_path = Path(tmp.name)
            try:
                result = diagnose(algorithm, csv_path, parameters=parameters)
            finally:
                csv_path.unlink(missing_ok=True)
        else:
            body = json.loads(request.body.decode("utf-8") or "{}")
            algorithm = body.get("algorithm", "hier14")
            dataset = None
            if body.get('dataset_id'):
                from datasets.models import Dataset
                dataset = Dataset.objects.get(pk=body['dataset_id'])
                csv_path = dataset.file.path
            else: csv_path = body.get("csv_path")
            if not csv_path:
                return JsonResponse({"ok": False, "error": "请上传 CSV 文件或提供 csv_path"}, status=400)
            result = diagnose(algorithm, csv_path, dataset, body.get('parameters'), body.get('source_id'))
        return JsonResponse({"ok": True, "model": result.get("algorithm", algorithm), "result": result})
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc), "model": algorithm or "unknown"}, status=503)


@csrf_exempt
def batch_predict(request):
    """Run one diagnosis algorithm over many stored datasets.

    The endpoint is intentionally synchronous and bounded (200 datasets) so it
    remains deployable without Redis/Celery in the offline package. Callers can
    submit chunks for larger campaigns and receive a per-dataset error list.
    """
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': '仅支持 POST'}, status=405)
    try:
        body = json.loads(request.body.decode('utf-8') or '{}')
        ids = body.get('dataset_ids')
        if not isinstance(ids, list) or not ids:
            return JsonResponse({'ok': False, 'error': 'dataset_ids 必须是非空数组'}, status=400)
        if len(ids) > 200:
            return JsonResponse({'ok': False, 'error': '单次最多诊断 200 个数据集,请分批提交'}, status=400)
        algorithm = body.get('algorithm', 'hier14')
        from datasets.models import Dataset
        output = []
        for dataset_id in ids:
            item = {'dataset_id': dataset_id}
            try:
                dataset = Dataset.objects.get(pk=dataset_id)
                item.update({'status': 'success', 'result': diagnose(algorithm, dataset.file.path, dataset, body.get('parameters'))})
            except Dataset.DoesNotExist:
                item.update({'status': 'failed', 'error': '数据集不存在'})
            except Exception as exc:
                item.update({'status': 'failed', 'error': str(exc)})
            output.append(item)
        return JsonResponse({'ok': True, 'algorithm': algorithm, 'total': len(output), 'success': sum(x['status'] == 'success' for x in output), 'failed': sum(x['status'] == 'failed' for x in output), 'results': output})
    except Exception as exc:
        return JsonResponse({'ok': False, 'error': str(exc)}, status=400)


def _run_algorithm(algorithm, csv_path, dataset=None, parameters=None):
    if algorithm == "hier14":
        from .input_adapter import predict_hier14
        # Live telemetry and evaluations retain the fixed model unless they
        # explicitly opt in; the diagnosis page opts in through diagnose().
        return predict_hier14(csv_path, {'input_mode': 'strict', **(parameters or {})})
    if algorithm == "msfg_teams_rt":
        try:
            return msfg_teams_pvalues(csv_path, dataset=dataset)
        except ValueError as exc:
            # 保持上传旧版 scope CSV 的兼容性；有 P_values 时优先使用新算法。
            return msfg_teams_rt(csv_path)
    if algorithm == "pca_iforest": return pca_iforest(csv_path, parameters=parameters or {})
    raise ValueError("未知诊断算法,可选 hier14、msfg_teams_rt、pca_iforest")

@csrf_exempt
def simulate_inject(request):
    from simulation_demo.views import run
    return run(request)
