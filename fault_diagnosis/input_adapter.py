"""Input contracts and an explicitly separate detector for sparse telemetry."""
from __future__ import annotations

import csv
import io
import tempfile
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pandas as pd
from django.core.files.uploadedfile import SimpleUploadedFile

from datasets.batch_processing import normalize_text_upload
from datasets.schema import column_role, normalized_column, timestamp_scale

# The deployed model contract; never fill absent physical channels with zeros.
RAW_COLUMNS = ['X', 'Y', 'H', 'Vx', 'Vy', 'Vz', 'FT', 'Roll', 'Pitch', 'Yaw',
               'S1', 'S2', 'S3', 'S4', 'S5', 'S6', 'S7', 'S8', 'S9',
               'S10_X', 'S10_Y', 'S10_Z', 'S11', 'S12', 'S13', 'S14', 'S15', 'S16', 'S17']
EXCLUDED = {'rul', 'remaininglife', 'remainingusefullife', '寿命', '剩余寿命',
            'label', 'labels', 'fault', 'faulttype', '故障', '故障类型',
            'system', 'component', 'name', 'id'}
DEFAULTS = {'input_mode': 'auto', 'window_size': 30, 'stride': 15,
            'baseline_fraction': .2, 'threshold': 3., 'smoothing_window': 1}


def _validated_header(header):
    header = [c.strip() for c in header]
    if not header or len(set(header)) != len(header) or any(not c for c in header):
        raise ValueError('数据列名不能为空或重复')
    return header


def read_columns(path):
    """Read CSV field names without loading the full telemetry matrix.

    Text recorder formats still use their existing normalization. Full data
    validation remains in read_frame and the actual diagnosis entry points.
    """
    path = Path(path)
    if path.suffix.lower() != '.csv':
        return list(read_frame(path))
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            with path.open(encoding=encoding, newline='') as handle:
                reader = csv.reader(handle)
                header = _validated_header(next(reader, []))
                if not any(row for row in reader):
                    raise ValueError('数据集为空')
                return header
        except UnicodeDecodeError:
            if encoding == 'gb18030':
                raise


def read_frame(path):
    path = Path(path)
    if path.suffix.lower() not in {'.csv', '.txt', '.data'}:
        raise ValueError('诊断输入支持 CSV、TXT、DATA 文件')
    raw = path.read_bytes()
    if path.suffix.lower() in {'.txt', '.data'}:
        normalized, _ = normalize_text_upload(SimpleUploadedFile(path.name, raw))
        raw = normalized.read()
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('gb18030')
    # Check the header before pandas can silently rename duplicate columns.
    header = _validated_header(next(csv.reader(io.StringIO(text)), []))
    frame = pd.read_csv(io.StringIO(text), float_precision='round_trip')
    frame.columns = header
    if frame.empty:
        raise ValueError('数据集为空')
    return frame


def _number(value, name, low, high, integer=False):
    if isinstance(value, bool):
        raise ValueError(f'{name} 必须为数值')
    try:
        number = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f'{name} 必须为数值') from exc
    if not np.isfinite(number) or not low <= number <= high or integer and number != int(number):
        raise ValueError(f'{name} 必须在 {low}～{high} 范围内' + ('且为整数' if integer else ''))
    return int(number) if integer else number


def config(parameters=None):
    if parameters is None:
        parameters = {}
    if not isinstance(parameters, dict):
        raise ValueError('parameters 必须为对象')
    result = {**DEFAULTS, **parameters}
    if result['input_mode'] not in {'auto', 'strict', 'generic'}:
        raise ValueError('输入适配方式支持 auto、strict、generic')
    for name, low, high, integer in [('window_size', 2, 1000, True), ('stride', 1, 1000, True),
                                    ('baseline_fraction', .05, .5, False), ('threshold', .5, 50, False),
                                    ('smoothing_window', 1, 51, True)]:
        result[name] = _number(result[name], name, low, high, integer)
    if result['stride'] > result['window_size']:
        raise ValueError('滑动步长不能大于窗口长度')
    return result


def finite(frame, column):
    try:
        values = pd.to_numeric(frame[column], errors='raise').to_numpy(dtype=float)
    except (ValueError, TypeError) as exc:
        raise ValueError(f'{column} 列必须为有效数值') from exc
    if not np.isfinite(values).all():
        raise ValueError(f'{column} 列含缺失值或非有限数值')
    return values


def adapt(frame, options):
    time_column = options.get('time_column')
    if time_column:
        if time_column not in frame or normalized_column(time_column) in EXCLUDED or column_role(time_column) == 'fault_label':
            raise ValueError('所选时间字段不存在或属于标签字段')
    else:
        candidates = [c for c in frame if column_role(c) == 'timestamp']
        if len(candidates) != 1:
            raise ValueError('请选择唯一时间戳列；支持负数及非零起点')
        time_column = candidates[0]
    times = finite(frame, time_column) * timestamp_scale(time_column)
    if np.any(np.diff(times) <= 0):
        raise ValueError('时间戳必须严格递增；允许负数和非零起点，请处理重复或倒序时间')
    mapping = options.get('column_mapping', {})
    if not isinstance(mapping, dict) or any(c not in RAW_COLUMNS for c in mapping):
        raise ValueError('column_mapping 必须为模型字段到实际测点的映射对象')
    resolved = {}
    for target in RAW_COLUMNS:
        if target in mapping:
            source = mapping[target]
            if not isinstance(source, str) or source not in frame:
                raise ValueError(f'{target} 映射的实际测点不存在')
        else:
            candidates = [c for c in frame if normalized_column(c) == normalized_column(target)]
            if len(candidates) > 1:
                raise ValueError(f'{target} 存在多个别名，请显式选择测点')
            source = candidates[0] if candidates else None
        if source:
            if source == time_column or column_role(source) != 'parameter' or normalized_column(source) in EXCLUDED:
                raise ValueError(f'{target} 不能映射时间戳或标签字段')
            resolved[target] = source
    if len(set(resolved.values())) != len(resolved):
        raise ValueError('多个模型字段不能共用同一测点；请核对物理含义和单位')
    missing = [c for c in RAW_COLUMNS if c not in resolved]
    return times, time_column, resolved, missing


@contextmanager
def normalized_input(path):
    """Give every diagnosis entry point the same text/encoding support."""
    frame = read_frame(path)
    with tempfile.TemporaryDirectory(prefix='phm-diagnosis-') as folder:
        normalized = Path(folder) / 'input.csv'
        frame.to_csv(normalized, index=False, encoding='utf-8-sig')
        yield frame, normalized


def predict_hier14(path, parameters=None):
    from .service import DiagnosisService
    options = config(parameters)
    frame = read_frame(path)
    times, time_column, mapping, missing = adapt(frame, options)
    if options['input_mode'] == 'strict' and missing:
        raise ValueError('Hier14 固定模型缺少字段: ' + ', '.join(missing) +
                         '。可配置同义测点映射，或选择自动适配/通用参数检测。')
    if options['input_mode'] == 'generic' or missing:
        result = generic_detect(frame, times, time_column, options)
        result['input_adaptation'].update({'missing_model_columns': missing, 'column_mapping': mapping,
                                           'reason': 'explicit_generic' if options['input_mode'] == 'generic' else 'missing_model_columns'})
        return result
    trained = pd.DataFrame({'Time': times, **{c: finite(frame, source) for c, source in mapping.items()}})
    with tempfile.TemporaryDirectory(prefix='phm-hier14-') as folder:
        prepared = Path(folder) / 'mapped.csv'
        trained.to_csv(prepared, index=False)
        result = DiagnosisService.instance().predict(prepared)
    result.update({'requested_algorithm': 'hier14', 'prediction_mode': 'trained_hier14',
                   'trained_model_used': True,
                   'input_adaptation': {'input_mode': options['input_mode'], 'time_column': time_column,
                                        'time_origin': float(times[0]), 'time_range': [float(times[0]), float(times[-1])],
                                        'time_scale_to_seconds': timestamp_scale(time_column),
                                        'column_mapping': mapping, 'missing_model_columns': [],
                                        'note': '字段映射不转换测量单位；需确认物理含义、单位与训练数据一致。'}})
    return result


def generic_detect(frame, times, time_column, options):
    if len(frame) < 8:
        raise ValueError('通用参数检测至少需要 8 行采样数据')
    selected = options.get('signal_columns')
    if selected is not None and (not isinstance(selected, list) or not selected or
                                 any(not isinstance(c, str) for c in selected) or len(set(selected)) != len(selected)):
        raise ValueError('signal_columns 必须为非空且不重复的参数列名数组')
    signals, data = [], []
    for column in selected if selected is not None else frame.columns:
        if column not in frame or column == time_column or column_role(column) != 'parameter' or normalized_column(column) in EXCLUDED:
            if selected is not None:
                raise ValueError(f'{column} 不存在或属于时间/标签字段，不能参与检测')
            continue
        if selected is None and not pd.to_numeric(frame[column], errors='coerce').notna().any():
            continue
        if options.get('_allow_missing'):
            try:
                values = pd.to_numeric(frame[column], errors='raise').to_numpy(dtype=float)
            except (TypeError, ValueError) as exc:
                raise ValueError(f'{column} 列必须为有效数值') from exc
            if np.isinf(values).any():
                raise ValueError(f'{column} 列含非有限数值')
            data.append(values)
        else:
            data.append(finite(frame, column))
        signals.append(column)
    if not signals:
        raise ValueError('通用参数检测需要至少一个有效数值参数；时间、故障和寿命标签不参与检测')
    values = np.column_stack(data)
    if options.get('_allow_missing') and not np.isfinite(values).all():
        return sparse_generic_detect(frame, times, time_column, options, signals, values)
    count = max(3, int(np.ceil(len(frame) * options['baseline_fraction'])))
    reference = values[:count]
    center = np.median(reference, axis=0)
    scale = np.maximum(1.4826 * np.median(np.abs(reference - center), axis=0),
                       np.maximum(np.abs(center) * .01, 1e-9))
    smooth = pd.DataFrame(values).rolling(options['smoothing_window'], min_periods=1).median().to_numpy()
    z = np.abs((smooth - center) / scale)
    size = min(options['window_size'], len(frame) - count)
    stride = min(options['stride'], size)
    starts = list(range(count, len(frame) - size + 1, stride))
    if starts[-1] + size < len(frame):
        starts.append(len(frame) - size)
    skipped_windows = 0
    if options.get('_max_time_gap'):
        # Merged recorder channels retain real gaps. A detector window may
        # only use consecutive samples within a recorded time segment.
        valid_starts = [s for s in starts if not np.any(np.diff(times[s:s+size]) > options['_max_time_gap'])]
        skipped_windows = len(starts) - len(valid_starts)
        starts = valid_starts
        if not starts:
            raise ValueError('批次采样空档较多，没有足够连续采样组成检测窗口；请调小窗口或核对原始数据')
    windows = []
    for index, start in enumerate(starts):
        end = start + size
        scores = z[start:end].mean(axis=0)
        score = float(scores.max())
        abnormal = score > options['threshold']
        windows.append({'window_index': index, 'time_start': float(times[start]), 'time_end': float(times[end-1]),
                        'pred_name': '参数偏离参考段' if abnormal else '正常', 'confidence': None,
                        'anomaly_score': score, 'is_anomaly': abnormal,
                        'anomalous_signals': [signals[i] for i in np.flatnonzero(scores > options['threshold'])]})
    abnormal = any(w['is_anomaly'] for w in windows)
    label = '参数偏离参考段（异常）' if abnormal else '未发现显著偏离（相对参考段）'
    evidence = [{'signal': signal, 'baseline': float(center[i]), 'scale': float(scale[i]),
                 'latest': float(values[-1, i]), 'z_score': float(z[-1, i]),
                 'max_window_score': max(float(z[s:s+size, i].mean()) for s in starts)} for i, signal in enumerate(signals)]
    return {'algorithm': '通用参数滑窗偏离检测', 'requested_algorithm': 'hier14',
            'prediction_mode': 'generic_anomaly', 'trained_model_used': False, 'model_mode': 'relative-baseline-window',
            'pred_name': windows[-1]['pred_name'], 'aggregate_pred_name': label, 'confidence': None,
            'decision': 'abnormal' if abnormal else 'normal', 'n_windows': len(windows), 'seq_len': size,
            'window_stride': stride, 'sample_dt': float(np.median(np.diff(times))),
            'skipped_gap_windows': skipped_windows,
            'class_probs': [], 'aggregate_class_probs': [], 'window_series': windows, 'evidence': evidence,
            'anomaly_threshold': options['threshold'], 'score_kind': 'mean_absolute_robust_z',
            'input_adaptation': {'input_mode': options['input_mode'], 'time_column': time_column,
                                 'time_scale_to_seconds': timestamp_scale(time_column),
                                 'time_origin': float(times[0]), 'time_range': [float(times[0]), float(times[-1])],
                                 'input_signals': signals, 'excluded_columns': [c for c in frame if c not in signals],
                                 'baseline_sample_count': count, 'baseline_fraction': options['baseline_fraction'],
                                 'baseline_time_range': [float(times[0]), float(times[count-1])],
                                 'requested_parameters': options,
                                 'gap_count': int(np.sum(np.diff(times) > 5 * np.median(np.diff(times))))},
            'limitations': ['初始参考段假定正常；工况切换也可能触发偏离，需结合实际数据标定。',
                            '此结果为参数异常检测，不是 Hier14 14 类故障识别，不能据此确定故障类型或部件。',
                            '偏离分数不是概率；不使用故障标签生成结论，不填充缺失模型测点。']}


def sparse_generic_detect(frame, times, time_column, options, signals, values):
    """Score each channel's observed windows without requiring joint coverage."""
    valid = np.isfinite(values)
    counts = valid.sum(axis=0)
    usable = counts >= 8
    if not usable.any():
        raise ValueError('通用参数检测至少需要一路参数具有 8 条有效采样数据')
    n, width = values.shape
    centers = np.full(width, np.nan)
    scales = np.full(width, np.nan)
    baseline_ends = np.full(width, n, dtype=int)
    baseline_info = {}
    remaining = []
    z = np.full_like(values, np.nan)
    max_gap = options.get('_max_time_gap') or 5 * float(np.median(np.diff(times)))
    time_breaks = np.r_[False, np.diff(times) > max_gap]
    for index, signal in enumerate(signals):
        positions = np.flatnonzero(valid[:, index])
        if not usable[index]:
            continue
        count = max(3, int(np.ceil(len(positions) * options['baseline_fraction'])))
        reference = values[positions[:count], index]
        center = float(np.median(reference))
        scale = max(1.4826 * float(np.median(np.abs(reference-center))), abs(center)*.01, 1e-9)
        centers[index], scales[index] = center, scale
        baseline_ends[index] = positions[count-1]+1
        remaining.append(len(positions)-count)
        baseline_info[signal] = {'sample_count': count, 'time_start': float(times[positions[0]]),
                                'time_end': float(times[positions[count-1]])}
        segment_breaks = np.r_[True, np.diff(positions) > 1] | time_breaks[positions]
        for segment in np.split(positions, np.flatnonzero(segment_breaks)[1:]):
            smooth = pd.Series(values[segment, index]).rolling(options['smoothing_window'], min_periods=1).median().to_numpy()
            z[segment, index] = np.abs((smooth-center)/scale)
    size = min(options['window_size'], min(remaining))
    stride = min(options['stride'], size)
    first = int(baseline_ends[usable].min())
    starts = list(range(first, n-size+1, stride))
    if not starts or starts[-1]+size < n:
        starts.append(n-size)
    prefix_values = np.vstack([np.zeros(width), np.cumsum(np.nan_to_num(z, nan=0.), axis=0)])
    prefix_valid = np.vstack([np.zeros(width, dtype=int), np.cumsum(valid, axis=0)])
    prefix_breaks = np.r_[0, np.cumsum(time_breaks)]
    windows, max_scores = [], np.full(width, np.nan)
    skipped_windows = skipped_signal_windows = 0
    for start in starts:
        end = start+size
        eligible = usable & (start >= baseline_ends) & (prefix_valid[end]-prefix_valid[start] == size)
        if prefix_breaks[end]-prefix_breaks[start+1]:
            eligible[:] = False
        skipped_signal_windows += int((usable & ~eligible).sum())
        if not eligible.any():
            skipped_windows += 1
            continue
        scores = (prefix_values[end]-prefix_values[start])/size
        max_scores[eligible] = np.fmax(max_scores[eligible], scores[eligible])
        score = float(scores[eligible].max())
        abnormal = score > options['threshold']
        windows.append({'window_index': len(windows), 'time_start': float(times[start]),
                        'time_end': float(times[end-1]), 'pred_name': '参数偏离参考段' if abnormal else '正常',
                        'confidence': None, 'anomaly_score': score, 'is_anomaly': abnormal,
                        'anomalous_signals': [signals[i] for i in np.flatnonzero(eligible & (scores > options['threshold']))]})
    if not windows:
        raise ValueError('没有足够连续有效采样组成检测窗口，请调小检测窗口')
    abnormal = any(window['is_anomaly'] for window in windows)
    evidence = []
    for index, signal in enumerate(signals):
        if not np.isfinite(max_scores[index]):
            continue
        position = np.flatnonzero(valid[:, index])[-1]
        evidence.append({'signal': signal, 'baseline': float(centers[index]), 'scale': float(scales[index]),
                         'latest': float(values[position, index]), 'z_score': float(z[position, index]),
                         'max_window_score': float(max_scores[index])})
    active_signals = [item['signal'] for item in evidence]
    return {'algorithm': '通用参数滑窗偏离检测', 'requested_algorithm': 'hier14',
            'prediction_mode': 'generic_anomaly', 'trained_model_used': False, 'model_mode': 'relative-baseline-window',
            'pred_name': windows[-1]['pred_name'],
            'aggregate_pred_name': '参数偏离参考段（异常）' if abnormal else '未发现显著偏离（相对参考段）',
            'confidence': None, 'decision': 'abnormal' if abnormal else 'normal', 'n_windows': len(windows),
            'seq_len': size, 'window_stride': stride, 'sample_dt': float(np.median(np.diff(times))),
            'skipped_gap_windows': skipped_windows, 'skipped_signal_windows': skipped_signal_windows,
            'class_probs': [], 'aggregate_class_probs': [], 'window_series': windows, 'evidence': evidence,
            'anomaly_threshold': options['threshold'], 'score_kind': 'mean_absolute_robust_z',
            'input_adaptation': {'input_mode': options['input_mode'], 'time_column': time_column,
                                 'time_scale_to_seconds': timestamp_scale(time_column), 'time_origin': float(times[0]),
                                 'time_range': [float(times[0]), float(times[-1])], 'input_signals': active_signals,
                                 'excluded_columns': [c for c in frame if c not in active_signals],
                                 'baseline_fraction': options['baseline_fraction'], 'per_signal_baselines': baseline_info,
                                 'baseline_time_range': [min(v['time_start'] for v in baseline_info.values()),
                                                         max(v['time_end'] for v in baseline_info.values())],
                                 'baseline_sample_count': sum(v['sample_count'] for v in baseline_info.values()),
                                 'requested_parameters': {k: v for k, v in options.items() if not k.startswith('_')},
                                 'gap_count': int(time_breaks.sum()),
                                 'note': '每路参数独立取自身初始有效采样为参考；缺测窗口不使用该参数，其他参数继续检测。'},
            'limitations': ['初始参考段假定正常；工况切换也可能触发偏离，需结合实际数据标定。',
                            '各参数只在自身完整有效窗口内检测，不填充缺测值；不是多参数同步故障分类。',
                            '此结果为参数异常检测，不是 Hier14 14 类故障识别；偏离分数不是概率。']}
