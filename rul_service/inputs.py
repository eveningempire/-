"""Build the RUL model's HI input with the delivered, frozen preprocessing."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from django.conf import settings
from datasets.schema import column_role, normalized_column, timestamp_scale

HI_NAMES = {"hi_norm", "hi", "health_index", "health", "健康指数"}
HEALTH_MAIN_COMPONENT_NAMES = {
    1: '液氧泵', 2: '液氧涡轮', 3: '煤油管路', 4: '煤油阀门',
    5: '燃气发生器', 6: '燃烧室', 7: '喷管', 8: 'TVC',
    9: 'RCS', 10: '栅格舵', 11: '传感器', 12: '液氧管路',
    13: '液氧阀门', 14: '煤油泵', 15: '煤油涡轮',
}
COMPONENT_SIGNALS = dict(enumerate(
    ("P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8", "P10", "P9", "P12", "P14", "P15", "P16", "P17"),
    start=1,
))
COMPONENT_FEATURES = {
    **dict.fromkeys((1, 2, 3, 4, 7, 10, 12, 13, 14, 15), ("min", "mean", "rms", "max")),
    5: ("rms", "mean", "max", "min"),
    **dict.fromkeys((6, 8, 9), ("mean", "rms", "max", "min")),
    11: ("max", "rms", "mean", "min"),
}
SOURCE_REFERENCE = "health-main/backend/algorithm/views.py:component_eval; algotest/lifepredict.py"


def _validate_component_dataset(dataset, component, paired=False):
    if not dataset.structure_node_id:
        return
    actual = (dataset.structure_node.name or '').strip()
    aliases = {'氧涡轮': '液氧涡轮'}
    expected = HEALTH_MAIN_COMPONENT_NAMES[component]
    if aliases.get(actual, actual) != expected:
        label = '配套派生数据集' if paired else '数据集'
        raise ValueError(f'{label}已关联 PBS 部件“{actual}”,与所选寿命模型“{expected}”不一致;请先核对部件映射')


def _read(dataset):
    if not dataset.file or Path(dataset.file.name).suffix.lower() not in {'.csv', '.txt', '.data'}:
        raise ValueError("寿命预测支持 CSV、TXT、DATA 数据集")
    if Path(dataset.file.name).suffix.lower() in {'.txt', '.data'}:
        from django.core.files.uploadedfile import SimpleUploadedFile
        from datasets.batch_processing import normalize_text_upload
        normalized, _ = normalize_text_upload(SimpleUploadedFile(Path(dataset.file.name).name,
                                                                 Path(dataset.file.path).read_bytes()))
        frame = pd.read_csv(normalized, encoding='utf-8-sig')
    else:
        frame = pd.read_csv(dataset.file.path, encoding="utf-8-sig")
    frame.columns = [str(column).strip() for column in frame.columns]
    if frame.columns.duplicated().any():
        raise ValueError("CSV 含重复列名")
    if frame.empty:
        raise ValueError("数据集为空")
    return frame


def _time_column(frame):
    columns = [column for column in frame if column_role(column) == 'timestamp']
    if len(columns) > 1:
        raise ValueError('存在多个时间戳列，请只保留一个时间戳列')
    return columns[0] if columns else None


def _finite_column(frame, column):
    try:
        values = pd.to_numeric(frame[column], errors="raise").to_numpy(dtype=float)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{column} 列必须为有效数值") from exc
    if not np.isfinite(values).all():
        raise ValueError(f"{column} 列含缺失值或非有限数值")
    return values


def _times(frame, required=False):
    column = _time_column(frame)
    if column is None:
        if required:
            raise ValueError("P 参数转 HI 需要 Time 时间戳列(秒)")
        return np.arange(len(frame), dtype=float), None
    times = _finite_column(frame, column) * timestamp_scale(column)
    if np.any(np.diff(times) < 0):
        raise ValueError("Time 时间戳必须按时间升序排列")
    return times, column


class MissingPairedDataset(ValueError):
    pass


def _paired_dataset(dataset):
    """Only follow registered task outputs or the imported archive manifest."""
    from datasets.models import Dataset
    from simulation_demo.models import FaultWorkflowTask

    for task in FaultWorkflowTask.objects.filter(dataset_id=dataset.pk, status="completed"):
        exports = task.simulation_output.get("datasets", [])
        raw = next((item for item in exports if item.get("dataset_id") == dataset.pk), None)
        if raw is None or raw.get("path") != dataset.file.name:
            continue
        for item in exports:
            if item.get("component") != "派生参数":
                continue
            candidate = Dataset.objects.filter(pk=item.get("dataset_id"), file=item.get("path")).first()
            if candidate and Path(candidate.file.path).parent == Path(dataset.file.path).parent:
                return candidate

    manifest_path = Path(settings.MEDIA_ROOT) / "datasets" / "simulate_data_+1" / "import_manifest.json"
    if manifest_path.is_file():
        entries = json.loads(manifest_path.read_text(encoding="utf-8"))["files"]
        raw = next((item for item in entries if item.get("dataset_id") == dataset.pk
                    and item.get("file") == dataset.file.name), None)
        if raw:
            original = Path(raw["member"])
            paired_member = original.with_name(original.stem + "_P.csv").as_posix()
            entry = next((item for item in entries if item.get("member") == paired_member), None)
            if entry:
                candidate = Dataset.objects.filter(pk=entry["dataset_id"], file=entry["file"]).first()
                if candidate and Path(candidate.file.path).parent == Path(dataset.file.path).parent:
                    return candidate
    raise MissingPairedDataset("原始状态量没有可核验的同次仿真派生参数;请选对应的派生参数 CSV(P1～P17)或带 HI 的数据集")


def _prepare_trained(dataset, component_id, asset_dir):
    component = int(component_id)
    if component not in COMPONENT_SIGNALS:
        raise ValueError("部件模型编号必须为 1 到 15")
    _validate_component_dataset(dataset, component)
    frame = _read(dataset)
    hi_column = next((column for column in frame if column.lower() in HI_NAMES), None)
    source = dataset
    paired = False
    if hi_column is not None:
        hi = _finite_column(frame, hi_column)
        if np.any((hi < 0) | (hi > 1)):
            raise ValueError("提供的 HI 必须为 0 到 1 的有限数值")
        times, time_column = _times(frame)
        metadata = {"method": "provided_hi", "input_signal": hi_column, "feature_order": [],
                    "window_seconds": None, "step_seconds": None, "time_column": time_column,
                    "clipped_fraction": 0.0, "calibration": "provided_hi"}
    else:
        signal = COMPONENT_SIGNALS[component]
        if signal not in frame:
            if any(column.startswith("P") and column[1:].isdigit() for column in frame):
                raise ValueError(f"所选部件模型需要 {signal} 列")
            source = _paired_dataset(dataset)
            _validate_component_dataset(source, component, paired=True)
            paired_frame = _read(source)
            selected_times, _ = _times(frame, required=True)
            paired_times, _ = _times(paired_frame, required=True)
            if not np.array_equal(selected_times, paired_times):
                raise ValueError("原始状态量与配套派生参数的 Time 时间轴不一致,不能用于寿命预测")
            frame, paired = paired_frame, True
        if signal not in frame:
            raise ValueError(f"配套派生参数缺少模型所需的 {signal} 列")
        values = _finite_column(frame, signal)
        source_times, time_column = _times(frame, required=True)
        starts = np.arange(source_times[0], source_times[-1] - 1e-9, 1.0)
        features, times = [], []
        order = COMPONENT_FEATURES[component]
        # The stored scaler expects the training feature order, not the old
        # inference endpoint's inverse permutation of those feature names.
        for start in starts:
            left, right = np.searchsorted(source_times, (start, start + 2.0), side="left")
            window = values[left:right]
            if not len(window):
                continue
            stats = {"min": np.min(window), "max": np.max(window),
                     "mean": np.mean(window), "rms": np.sqrt(np.mean(np.square(window)))}
            features.append([stats[name] for name in order])
            times.append(float(start + 1.0))
        if not features:
            raise ValueError("没有可用的 2 秒 HI 特征窗口")
        scaler = joblib.load(asset_dir / "scaler.pkl")
        pca = joblib.load(asset_dir / "pca.pkl")
        meta = json.loads((asset_dir / "hi_meta.json").read_text(encoding="utf-8"))
        low, high = float(meta["global_min"]), float(meta["global_max"])
        if not np.isfinite((low, high)).all() or high <= low:
            raise ValueError("训练 HI 归一化元数据无效")
        raw_hi = pca.transform(scaler.transform(np.asarray(features, dtype=float))).reshape(-1)
        raw_hi = (raw_hi - low) / (high - low + 1e-8)
        reverse = signal in {"P5", "P6", "P12"}
        if reverse:
            raw_hi = 1.0 - raw_hi
        if not np.isfinite(raw_hi).all():
            raise ValueError("训练预处理生成了非有限 HI")
        clipped_fraction = float(np.mean((raw_hi < 0) | (raw_hi > 1)))
        hi = np.clip(raw_hi, 0.0, 1.0)
        metadata = {"method": "trained_pca", "input_signal": signal, "feature_order": list(order),
                    "window_seconds": 2.0, "step_seconds": 1.0, "time_column": time_column,
                    "clipped_fraction": clipped_fraction, "raw_hi_range": [float(raw_hi.min()), float(raw_hi.max())],
                    "reversed": reverse, "calibration": "trained_scaler_pca",
                    "normalization_range": [low, high], "reference": SOURCE_REFERENCE,
                    "preprocessing_assets": {name: hashlib.sha256((asset_dir / name).read_bytes()).hexdigest()
                                             for name in ("scaler.pkl", "pca.pkl", "hi_meta.json")},
                    "window_time_kind": "center"}
    metadata.update({"source_dataset_id": source.pk, "source_dataset_name": source.name,
                     "paired_dataset": paired, "source_row_count": len(frame),
                     "hi_count": len(hi), "excluded_feature_columns": ["Time", "FaultFlag"]})
    return {"values": hi.tolist(), "times": np.asarray(times).tolist(), "source": metadata}


def _prepare_generic(dataset, frame):
    """Relative condition trend from raw channels, never a trained-model HI."""
    times, time_column = _times(frame, required=True)
    if len(times) < 8:
        raise ValueError('通用参数适配至少需要 8 行采样数据')
    if np.any(np.diff(times) <= 0):
        raise ValueError('时间戳必须严格递增；允许负数和非零起点，请处理重复或倒序时间')
    excluded = {'rul', 'remaininglife', 'remainingusefullife', '寿命', '剩余寿命',
                'label', 'labels', 'fault', 'faulttype', '故障', '故障类型',
                'system', 'component', 'name', 'id'}
    # Only a registered merge may contain the intentional alignment blanks.
    # Independent CSVs and trained-model inputs retain their strict checks.
    batch_info = dataset.batch_info if dataset.batch_role == 'merged' else {}
    allow_missing = bool(batch_info.get('gap_value_count') and batch_info.get('signals'))
    signals, columns = [], []
    for column in frame:
        if column_role(column) != 'parameter' or normalized_column(column) in excluded:
            continue
        converted = pd.to_numeric(frame[column], errors='coerce')
        if not converted.notna().any():
            continue
        if allow_missing and column in batch_info['signals']:
            try:
                values = pd.to_numeric(frame[column], errors='raise').to_numpy(dtype=float)
            except (ValueError, TypeError) as exc:
                raise ValueError(f'{column} 列必须为有效数值') from exc
            if np.isinf(values).any():
                raise ValueError(f'{column} 列含非有限数值')
            columns.append(values)
        else:
            columns.append(_finite_column(frame, column))
        signals.append(column)
    if not signals:
        raise ValueError('通用参数适配需要时间戳及至少一个有效数值参数；故障标签和寿命标签不作为参数')
    data = np.column_stack(columns)
    if allow_missing and np.isnan(data).any():
        return _prepare_sparse_generic(dataset, frame, times, time_column, signals, data)
    # Use actual samples, at most one representative point per physical second.
    # This retains the original time origin and never fills gaps or pads sequences.
    bins = np.floor(times - times[0]).astype(np.int64)
    boundaries = np.r_[np.flatnonzero(np.diff(bins)) , len(times) - 1]
    baseline_count = min(len(times), max(3, int(np.ceil(len(times) * .2))))
    baseline = data[:baseline_count]
    center = np.median(baseline, axis=0)
    mad = np.median(np.abs(baseline - center), axis=0) * 1.4826
    scale = np.maximum(mad, np.maximum(np.abs(center) * .01, 1e-9))
    # Assumes an initial normal reference, without using fault/HI/RUL labels.
    smooth = pd.DataFrame(data).rolling(5, min_periods=1).median().to_numpy()
    distance = np.max(np.abs((smooth - center) / scale), axis=1)
    hi = np.exp(-np.minimum(distance[boundaries], 100.) / 6.)
    metadata = {'method': 'generic_relative', 'input_signal': ', '.join(signals),
                'input_signals': signals, 'feature_order': [], 'time_column': time_column,
                'time_scale_to_seconds': timestamp_scale(time_column),
                'time_origin': float(times[0]), 'time_range': [float(times[0]), float(times[-1])],
                'step_seconds': 1., 'window_seconds': None, 'window_time_kind': 'actual_sample',
                'baseline_sample_count': baseline_count, 'baseline_fraction': .2,
                'baseline_time_range': [float(times[0]), float(times[baseline_count - 1])],
                'baseline_center': dict(zip(signals, center.tolist())),
                'baseline_scale': dict(zip(signals, scale.tolist())),
                'filter': 'causal_rolling_median_5_samples',
                'calibration': 'unvalidated_relative_baseline',
                'assumption': '初始20%采样假定正常；后续工况变化也会改变相对HI。',
                'source_dataset_id': dataset.pk, 'source_dataset_name': dataset.name,
                'paired_dataset': False, 'source_row_count': len(frame), 'hi_count': len(hi),
                'clipped_fraction': 0., 'excluded_feature_columns': [c for c in frame if c not in signals],
                'gap_count': int(np.sum(np.diff(times) > 5 * np.median(np.diff(times))))}
    if len(hi) < 3:
        # Very short records remain usable for a trend; no artificial time extension.
        metadata.update({'step_seconds': None, 'window_time_kind': 'actual_sample',
                         'short_record': True, 'hi_count': len(times)})
        hi = np.exp(-np.minimum(distance, 100.) / 6.)
        boundaries = np.arange(len(times))
    return {'values': hi.tolist(), 'times': times[boundaries].tolist(), 'source': metadata}


def _prepare_sparse_generic(dataset, frame, times, time_column, signals, data):
    """Use each channel's observations; never carry a value across a gap.

    A changing set of observed channels changes the aggregate HI definition.
    Record the most recent continuous interval with identical coverage so the
    trend estimator cannot interpret that coverage change as degradation.
    """
    valid = np.isfinite(data)
    usable = valid.sum(axis=0) >= 8
    ignored = [signal for signal, keep in zip(signals, usable) if not keep]
    if not usable.any():
        raise ValueError('通用参数适配至少需要一路参数具有 8 条有效采样数据')
    data, valid = data[:, usable], valid[:, usable]
    signals = [signal for signal, keep in zip(signals, usable) if keep]
    scores = np.full_like(data, np.nan)
    period = float(np.median(np.diff(times)))
    max_gap = 5 * period
    baseline_info, centers, scales = {}, {}, {}
    for index, signal in enumerate(signals):
        positions = np.flatnonzero(valid[:, index])
        count = max(3, int(np.ceil(len(positions) * .2)))
        reference = data[positions[:count], index]
        center = float(np.median(reference))
        scale = max(float(np.median(np.abs(reference-center))) * 1.4826, abs(center)*.01, 1e-9)
        centers[signal], scales[signal] = center, scale
        baseline_info[signal] = {'sample_count': count, 'valid_sample_count': len(positions),
                                 'time_start': float(times[positions[0]]),
                                 'time_end': float(times[positions[count-1]]),
                                 'last_observed_time': float(times[positions[-1]])}
        breaks = (np.diff(positions) > 1) | (np.diff(times[positions]) > max_gap)
        for segment in np.split(positions, np.flatnonzero(breaks)+1):
            smooth = pd.Series(data[segment, index]).rolling(5, min_periods=1).median().to_numpy()
            scores[segment, index] = np.abs((smooth-center)/scale)
    observed = valid.any(axis=1)
    positions = np.flatnonzero(observed)
    bins = np.floor(times[positions]-times[0]).astype(np.int64)
    boundaries = positions[np.r_[np.flatnonzero(np.diff(bins)), len(positions)-1]]
    if len(boundaries) < 3:
        boundaries = positions
    distance = np.max(np.where(valid, scores, -np.inf), axis=1)
    hi = np.exp(-np.minimum(distance[boundaries], 100.)/6.)
    coverage_breaks = np.r_[True, np.any(valid[1:] != valid[:-1], axis=1) |
                            (np.diff(times) > max_gap)]
    segment_ids = np.cumsum(coverage_breaks)
    last_segment = segment_ids[boundaries[-1]]
    trend_start = int(np.searchsorted(segment_ids[boundaries], last_segment))
    metadata = {'method': 'generic_relative', 'input_signal': ', '.join(signals),
                'input_signals': signals, 'feature_order': [], 'time_column': time_column,
                'time_scale_to_seconds': timestamp_scale(time_column),
                'time_origin': float(times[0]), 'time_range': [float(times[0]), float(times[-1])],
                'step_seconds': 1. if len(np.unique(bins)) >= 3 else None,
                'window_seconds': None, 'window_time_kind': 'actual_sample',
                'baseline_fraction': .2, 'per_signal_baselines': baseline_info,
                'baseline_sample_count': sum(item['sample_count'] for item in baseline_info.values()),
                'baseline_time_range': [min(item['time_start'] for item in baseline_info.values()),
                                        max(item['time_end'] for item in baseline_info.values())],
                'baseline_center': centers, 'baseline_scale': scales,
                'filter': 'causal_rolling_median_5_samples_within_observed_segments',
                'calibration': 'unvalidated_relative_baseline',
                'assumption': '各参数最初20%有效采样假定正常；工况变化和测点覆盖变化也会影响相对HI。',
                'source_dataset_id': dataset.pk, 'source_dataset_name': dataset.name,
                'paired_dataset': False, 'source_row_count': len(frame), 'hi_count': len(hi),
                'clipped_fraction': 0., 'excluded_feature_columns': [c for c in frame if c not in signals],
                'gap_policy': 'per_signal_observed_segments', 'missing_value_count': int(np.isnan(data).sum()),
                'gap_count': int(np.sum(np.diff(times) > max_gap)),
                'excluded_unobserved_rows': int((~observed).sum()), 'ignored_signals': ignored,
                'observed_parameter_counts': valid[boundaries].sum(axis=1).tolist(),
                'trend_start_index': trend_start, 'trend_sample_count': len(hi)-trend_start,
                'trend_time_range': [float(times[boundaries[trend_start]]), float(times[boundaries[-1]])],
                'trend_note': '仅在最新连续且测点覆盖一致的区间拟合趋势；缺测不补零、不延续上一值。'}
    return {'values': hi.tolist(), 'times': times[boundaries].tolist(), 'source': metadata}


def prepare(dataset, component_id, asset_dir, input_mode='auto'):
    if input_mode not in {'auto', 'strict', 'generic'}:
        raise ValueError('输入适配方式支持 auto、strict、generic')
    if dataset.batch_role == 'merged' and dataset.batch_info.get('stale'):
        raise ValueError('批次原始文件已变化，请先在数据管理中重新合并')
    if input_mode == 'strict':
        return _prepare_trained(dataset, component_id, asset_dir)
    frame = _read(dataset)
    known = any(c.lower() in HI_NAMES or (c.startswith('P') and c[1:].isdigit()) for c in frame)
    if input_mode == 'generic':
        return _prepare_generic(dataset, frame)
    if known:
        return _prepare_trained(dataset, component_id, asset_dir)
    try:
        _paired_dataset(dataset)
    except MissingPairedDataset:
        return _prepare_generic(dataset, frame)
    # A registered pair must still satisfy its timestamps, PBS and model contract.
    return _prepare_trained(dataset, component_id, asset_dir)
