"""Identify acquisition batches and align their channels on an absolute time axis."""
from __future__ import annotations

import hashlib
import io
import re
import tempfile
from types import SimpleNamespace
from collections import Counter
from datetime import datetime
from pathlib import Path, PurePosixPath

import numpy as np
import pandas as pd
from django.core.files import File
from django.core.files.storage import default_storage
from django.db import transaction

from .models import Dataset
from .schema import column_roles, timestamp_scale


class BatchAlignmentError(ValueError):
    pass


def batch_identity(source_path, explicit_label=''):
    # Browser upload filenames lose directory information; source_path is sent
    # separately and is only a label, never a path to open on the server.
    path = PurePosixPath(str(source_path).replace('\\', '/'))
    parent = path.parent
    if parent.name.casefold() in {'select', 'selected', '测点'}:
        parent = parent.parent
    if str(parent) not in {'', '.'}:
        # The confirmed import contract treats each simulation folder as an
        # acquisition. A display label must never collapse distinct folders.
        label, identity, method = str(explicit_label).strip() or parent.name, str(parent), 'folder'
    elif explicit_label:
        label, identity, method = str(explicit_label).strip(), str(explicit_label).strip(), 'explicit'
    else:
        stamp = re.search(r'(?<!\d)(20\d{2}[-_]?\d{2}[-_]?\d{2})[T_ -]?(\d{2}[-_:]?\d{2}[-_:]?\d{2})(?!\d)', path.stem)
        if stamp:
            digits = re.sub(r'\D', '', stamp.group())
            try:
                label = datetime.strptime(digits, '%Y%m%d%H%M%S').strftime('%Y-%m-%d %H:%M:%S')
            except ValueError:
                return None
            identity, method = f'{parent}/{digits}', 'filename_timestamp'
        else:
            return None
    if not label or len(label) > 200:
        raise ValueError('批次名称必须为 1～200 个字符')
    return {'batch_key': hashlib.sha256(f'{method}:{identity}'.encode()).hexdigest(),
            'batch_label': label, 'batch_role': 'member', 'source_path': str(path),
            'batch_info': {'identified_by': method}}


def merge_batch(batch_key, members=None, import_audit=None):
    """Create a CSV snapshot across the channels' combined time coverage.

    Continuous channels use linear interpolation, label channels use nearest
    samples. No extrapolation or interpolation across gaps over five periods.
    Original normalized files retain every source timestamp and measurement.
    """
    if members is None:
        dataset = Dataset.objects.filter(batch_key=batch_key, batch_role='merged').first()
        if dataset and dataset.batch_info.get('sources'):
            members = stored_members(dataset)
        else:
            members = list(Dataset.objects.filter(batch_key=batch_key, batch_role='member').order_by('source_path', 'id'))
    if not members:
        raise ValueError('批次没有可用的原始测点')
    channels, sources, signatures = [], [], set()
    for member in members:
        # Header inspection before loading prevents silently renamed columns.
        from .batch_processing import iter_rows
        columns, reader = iter_rows(member.file.path)
        next(reader, None)
        if hasattr(reader, 'close'):
            reader.close()
        if len(columns) != len(set(columns)):
            raise ValueError(f'{member.name} 存在重名字段')
        roles = column_roles(columns)
        time_column = roles['time_column']
        if not time_column:
            raise ValueError(f'{member.name} 没有可识别的时间戳列，不能按行合并')
        suffix = Path(member.file.name).suffix.lower()
        if suffix == '.csv':
            frame = pd.read_csv(member.file.path, encoding='utf-8-sig', float_precision='round_trip')
        else:
            _, reader = iter_rows(member.file.path)
            frame = pd.DataFrame(reader, columns=columns)
        times = pd.to_numeric(frame[time_column], errors='coerce').to_numpy(dtype=float) * timestamp_scale(time_column)
        if len(times) < 2 or not np.isfinite(times).all() or np.any(np.diff(times) <= 0):
            raise ValueError(f'{member.name} 的时间戳必须为有限且严格递增的数值（至少两行）')
        period = float(np.median(np.diff(times)))
        # Source identity avoids including the same uploaded source twice.
        signature = (member.source_path, tuple(columns))
        if signature in signatures:
            raise ValueError(f'{member.source_path} 重复导入，请删除重复记录后重试')
        signatures.add(signature)
        source = {**getattr(member, 'source_info', {}), 'name': member.name, 'source_path': member.source_path,
                  'row_count': len(times), 'time_start': float(times[0]), 'time_end': float(times[-1]),
                  'sample_period': period, 'time_column': time_column}
        if not source.get('source_id'):
            source['source_id'] = hashlib.sha256(member.source_path.encode()).hexdigest()[:24]
            source['file'] = member.file.name
        sources.append(source)
        for column in columns:
            if column == time_column:
                continue
            values = pd.to_numeric(frame[column], errors='coerce').to_numpy(dtype=float)
            if not np.isfinite(values).any():
                continue
            if not np.isfinite(values).all():
                raise ValueError(f'{member.name} 的 {column} 含缺失或无效数值')
            channels.append({'column': column, 'times': times, 'values': values, 'period': period,
                             'source': source, 'label': column == roles['fault_flag_column']})
    if not channels:
        raise ValueError('批次没有可合并的数值参数')
    anchor = max(channels, key=lambda channel: channel['period'])
    from .batch_processing import MAX_COLUMNS
    if len(channels) > MAX_COLUMNS - 2:
        raise BatchAlignmentError(f'合并数据最多支持 {MAX_COLUMNS - 2} 个参数，请按系统分组导入')
    # Keep the existing slowest-channel cadence, extending it to every source's
    # coverage. Separate intervals avoid allocating rows across empty time spans.
    intervals = []
    for start, end in sorted((channel['times'][0], channel['times'][-1]) for channel in channels):
        if intervals and start <= intervals[-1][1]:
            intervals[-1][1] = max(intervals[-1][1], end)
        else:
            intervals.append([start, end])
    period = anchor['period']
    counts_by_interval = [max(1, int(np.floor((end-start)/period)) + 1) for start, end in intervals]
    boundaries = np.array([value for channel in channels for value in (channel['times'][0], channel['times'][-1])])
    if len(sources) == 1:
        timeline = anchor['times']
    elif (sum(counts_by_interval) + len(boundaries)) * len(channels) > 20_000_000:
        raise BatchAlignmentError('合并结果超过 2000 万数值单元，请按子系统分组导入；不会自动删除测点或降采样')
    else:
        timeline = np.unique(np.concatenate([start + np.arange(count) * period
                                            for (start, _), count in zip(intervals, counts_by_interval)] + [boundaries]))
    if len(timeline) * len(channels) > 20_000_000:
        raise BatchAlignmentError('合并结果超过 2000 万数值单元，请按子系统分组导入；不会自动删除测点或降采样')
    counts = Counter(channel['column'] for channel in channels)
    output, manifest, used, label_arrays = {'time': timeline}, {}, {'time', 'FaultFlag'}, []
    missing = 0
    for channel in channels:
        times, values = channel['times'], channel['values']
        right = np.clip(np.searchsorted(times, timeline), 1, len(times)-1)
        left = right-1
        exact = (times[left] == timeline) | (times[right] == timeline)
        gaps = ((timeline < times[0]) | (timeline > times[-1]) |
                ((~exact) & ((times[right]-times[left]) > 5 * channel['period'])))
        if channel['label']:
            if not np.isin(values, [0, 1]).all():
                raise ValueError('FaultFlag 必须为 0 或 1')
            nearest = np.where(timeline-times[left] <= times[right]-timeline, left, right)
            aligned = values[nearest].copy()
        else:
            aligned = np.interp(timeline, times, values)
        aligned[gaps] = np.nan
        missing += int(gaps.sum())
        column = channel['column']
        name = column if counts[column] == 1 and column not in used else f"{Path(channel['source']['source_path']).stem}::{column}"
        base, index = name, 2
        while name in used:
            name = f'{base} ({index})'
            index += 1
        used.add(name)
        if channel['label']:
            # Keep labels out of parameter inputs; inconsistent truth fails the
            # merge rather than manufacturing a single truth value.
            label_arrays.append(aligned)
        else:
            output[name] = aligned
            manifest[name] = {**channel['source'], 'original_column': column,
                              'display_label': f"{Path(channel['source']['source_path']).stem} · {column}"}
    if label_arrays:
        labels = label_arrays[0].copy()
        for other in label_arrays[1:]:
            shared = np.isfinite(labels) & np.isfinite(other)
            if np.any(labels[shared] != other[shared]):
                raise ValueError('同批次测点的 FaultFlag 标签不一致，请核对批次')
            use = ~np.isfinite(labels) & np.isfinite(other)
            labels[use] = other[use]
        output['FaultFlag'] = labels
    if len(output) - bool(label_arrays) < 2:
        raise ValueError('批次没有可合并的数值参数')
    info = {'identified_by': members[0].batch_info.get('identified_by'), 'source_count': len(sources),
            'sources': sources, 'signals': manifest, 'row_count': len(timeline),
            'time_start': float(timeline[0]), 'time_end': float(timeline[-1]),
            'sample_period': period, 'alignment': 'linear_union_interval',
            'alignment_note': '按所有文件的时间范围合并，以最慢测点周期采样；连续参数在自身有效范围内插值，缺测处留空。无需所有文件具有共同时间区间，原始文件保留全部采样。',
            'gap_value_count': missing,
            'quality_status': 'warning' if missing else 'valid', 'storage_version': 2,
            'batch_identity': members[0].batch_info.get('batch_identity', members[0].batch_label)}
    audit = import_audit or members[0].batch_info.get('upload_audit')
    if audit:
        info['upload_audit'] = audit
        info['import_summary'] = audit['summary']
        if audit['summary']['excluded_files'] or audit['summary']['removed_rows']:
            info['quality_status'] = 'warning'
    frame = pd.DataFrame(output)
    stored_name = None
    try:
        with tempfile.TemporaryDirectory(prefix='phm-batch-') as folder:
            csv_path = Path(folder) / 'merged.csv'
            frame.to_csv(csv_path, index=False, encoding='utf-8-sig')
            with transaction.atomic():
                dataset = Dataset.objects.filter(batch_key=batch_key, batch_role='merged').first()
                previous_file = dataset.file.name if dataset else None
                if dataset is None:
                    dataset = Dataset(batch_key=batch_key, batch_label=members[0].batch_label, batch_role='merged',
                                      name=members[0].batch_label, source=members[0].source)
                for field in ('system', 'component', 'fault_type', 'structure_node_id'):
                    values = {getattr(member, field) for member in members}
                    setattr(dataset, field, values.pop() if len(values) == 1 else None if field == 'structure_node_id' else '')
                dataset.batch_info = info
                with csv_path.open('rb') as handle:
                    dataset.file.save(f'batch-{batch_key[:16]}.csv', File(handle), save=False)
                stored_name = dataset.file.name
                dataset.save()
                if previous_file and previous_file != stored_name:
                    transaction.on_commit(lambda: dataset.file.storage.delete(previous_file))
        return dataset
    except Exception:
        if stored_name:
            Dataset._meta.get_field('file').storage.delete(stored_name)
        raise


def source_entry(dataset, source_id):
    if dataset.batch_role != 'merged':
        raise ValueError('只有整批数据包含内部文件')
    source = next((item for item in dataset.batch_info.get('sources', []) if item.get('source_id') == source_id), None)
    if not source or not source.get('file'):
        raise ValueError('批次中的文件不存在')
    return source


def input_path(dataset, source_id=None):
    """Resolve only a stored source identifier; never accept client file paths."""
    if source_id:
        return default_storage.path(source_entry(dataset, source_id)['file'])
    return dataset.file.path


def stored_members(dataset):
    return [SimpleNamespace(
        name=source['name'], source_path=source['source_path'], source=dataset.source,
        batch_label=dataset.batch_label, batch_info=dataset.batch_info,
        system=dataset.system, component=dataset.component, fault_type=dataset.fault_type,
        structure_node_id=dataset.structure_node_id, source_info=source,
        file=SimpleNamespace(path=default_storage.path(source['file']), name=source['file']),
    ) for source in dataset.batch_info.get('sources', [])]


def store_unaligned_batch(identity, members, audit, reason):
    """Keep cleaned channels available without inventing a joint time axis."""
    from .batch_processing import inspect_file
    sources = []
    for member in members:
        source = dict(member.source_info)
        quality = inspect_file(member.file.path)
        source.update(row_count=quality['row_count'],
                      time_start=quality['time_summary']['start'], time_end=quality['time_summary']['end'])
        sources.append(source)
    dataset = Dataset.objects.filter(batch_key=identity['batch_key'], batch_role='merged').first()
    previous = dataset.file.name if dataset else None
    if dataset is None:
        dataset = Dataset(batch_key=identity['batch_key'], batch_label=identity['batch_label'], batch_role='merged',
                          name=identity['batch_label'], source=members[0].source)
    for field in ('system', 'component', 'fault_type', 'structure_node_id'):
        values = {getattr(member, field) for member in members}
        setattr(dataset, field, values.pop() if len(values) == 1 else None if field == 'structure_node_id' else '')
    dataset.batch_info = {**identity['batch_info'], 'source_count': len(sources), 'sources': sources,
                          'signals': {}, 'row_count': 0, 'stale': True, 'alignment': 'not_aligned',
                          'alignment_note': '文件已保存，可从批次详情逐文件查看、检测和回放。整批对齐未完成：'+reason,
                          'quality_status': 'warning', 'upload_audit': audit, 'import_summary': audit['summary']}
    from django.core.files.base import ContentFile
    dataset.file.save(f'batch-{identity["batch_key"][:16]}.csv', ContentFile(b'\xef\xbb\xbftime\r\n'), save=False)
    try:
        dataset.save()
    except Exception:
        default_storage.delete(dataset.file.name)
        raise
    if previous:
        transaction.on_commit(lambda: default_storage.delete(previous))
    return dataset


def import_batch_files(entries, identity, cleaning=None):
    """Persist one dataset row, with its original files nested in a manifest.

    Failed imports roll back the whole batch, leaving any previous snapshot
    intact. Reimporting identical paths and contents reuses stored files.
    """
    from .batch_processing import inspect_file
    from .upload_cleaning import prepare_upload, UploadExcluded, CleaningImportError, aggregate
    existing = Dataset.objects.filter(batch_key=identity['batch_key'], batch_role='merged').first()
    previous = {item['source_path']: item for item in existing.batch_info.get('sources', [])} if existing else {}
    members = {member.source_path: member for member in stored_members(existing)} if existing else {}
    reports, created_files, replaced_files, seen = [], [], [], set()
    prior_audit = existing.batch_info.get('upload_audit', {}) if existing else {}
    audit_files = {item['source_path']: item for item in prior_audit.get('files', [])}
    try:
        for uploaded, entry in entries:
            path = entry.get('source_path') or uploaded.name
            if path in seen:
                raise ValueError(f'{path} 在本次导入中重复')
            seen.add(path)
            prior_excluded = audit_files.get(path, {})
            if prior_excluded.get('status') == 'excluded' and prior_excluded.get('original_file'):
                replaced_files.append(prior_excluded['original_file'])
            try:
                normalized, cleanup, raw = prepare_upload(uploaded, cleaning)
            except UploadExcluded as exc:
                uploaded.seek(0)
                original = default_storage.save(f"datasets/batches/{identity['batch_key']}/originals/{Path(uploaded.name).name}", uploaded)
                created_files.append(original)
                audit_files[path] = {**exc.report, 'source_path': path,
                                     'source_id': hashlib.sha256(path.encode()).hexdigest()[:24],
                                     'original_file': original}
                if path in members:
                    old_source = previous[path]
                    replaced_files.extend(old_source[key] for key in ('file', 'original_file') if old_source.get(key))
                    members.pop(path)
                prior = prior_audit.get('files', [])
                replaced_files.extend(item['original_file'] for item in prior
                                      if item['source_path'] == path and item.get('original_file'))
                reports.append({'file_name': uploaded.name, 'status': 'excluded', 'cleanup': exc.report})
                continue
            digest = hashlib.sha256()
            for chunk in normalized.chunks():
                digest.update(chunk)
            normalized.seek(0)
            content_hash = digest.hexdigest()
            old = previous.get(path)
            if old and old.get('sha256') == content_hash and default_storage.exists(old['file']):
                member = members[path]
                if cleanup:
                    original_hash = hashlib.sha256(raw).hexdigest()
                    if old.get('original_sha256') != original_hash:
                        original = default_storage.save(f"datasets/batches/{identity['batch_key']}/originals/{Path(uploaded.name).name}", File(io.BytesIO(raw)))
                        created_files.append(original)
                        if old.get('original_file'):
                            replaced_files.append(old['original_file'])
                        member.source_info = {**old, 'original_file': original, 'original_sha256': original_hash}
                    member.source_info = {**member.source_info, 'cleanup': cleanup}
                    audit_files[path] = {**cleanup, 'source_path': path}
                elif audit_files:
                    audit_files[path] = {'file_name': uploaded.name, 'source_path': path, 'status': 'unchanged',
                                         'output_rows': old.get('row_count', 0)}
                reports.append({'file_name': uploaded.name, 'status': 'imported', 'source_id': old['source_id'], 'reused': True})
                continue
            stored = default_storage.save(f"datasets/batches/{identity['batch_key']}/sources/{Path(normalized.name).name}", normalized)
            created_files.append(stored)
            report = inspect_file(default_storage.path(stored), display_name=uploaded.name)
            if report['quality_status'] == 'error':
                raise ValueError(f'{uploaded.name}: {report["quality_message"]}')
            source = {'source_id': hashlib.sha256(path.encode()).hexdigest()[:24],
                      'name': entry.get('name') or uploaded.name, 'source_path': path, 'file': stored,
                      'sha256': content_hash, 'quality_status': report['quality_status'],
                      'columns': report['columns']}
            if cleanup:
                original = default_storage.save(f"datasets/batches/{identity['batch_key']}/originals/{Path(uploaded.name).name}", File(io.BytesIO(raw)))
                created_files.append(original)
                source.update(cleanup=cleanup, original_file=original, original_sha256=hashlib.sha256(raw).hexdigest())
                audit_files[path] = {**cleanup, 'source_path': path}
            else:
                audit_files[path] = {'file_name': uploaded.name, 'source_path': path, 'status': 'unchanged',
                                     'output_rows': report['row_count']}
            member = SimpleNamespace(name=source['name'], source_path=path,
                file=SimpleNamespace(path=default_storage.path(stored), name=stored), source_info=source,
                source=entry.get('source', 'offline'), batch_label=identity['batch_label'], batch_info=identity['batch_info'],
                system=entry.get('system', ''), component=entry.get('component', ''), fault_type=entry.get('fault_type', ''),
                structure_node_id=entry.get('structure_node_id'))
            members[path] = member
            if old:
                replaced_files.append(old['file'])
                if old.get('original_file'):
                    replaced_files.append(old['original_file'])
            reports.append({'file_name': source['name'], 'status': 'imported', 'source_id': source['source_id'], 'report': report})
        if not members:
            raise CleaningImportError('没有符合清洗规则的文件；本次未发布数据集，请查看排除清单', list(audit_files.values()))
        audit = {'summary': aggregate(list(audit_files.values())), 'files': list(audit_files.values())} if audit_files else None
        with transaction.atomic():
            ordered_members = sorted(members.values(), key=lambda item: item.source_path)
            try:
                merged = merge_batch(identity['batch_key'], ordered_members, import_audit=audit)
            except BatchAlignmentError as exc:
                if not audit or not any(item.get('status') == 'cleaned' for item in audit['files']):
                    raise
                merged = store_unaligned_batch(identity, ordered_members, audit, str(exc))
            for filename in replaced_files:
                transaction.on_commit(lambda filename=filename: default_storage.delete(filename))
        for item in reports:
            item.update({'dataset_id': merged.pk, 'batch_key': merged.batch_key, 'batch_label': merged.batch_label})
        return merged, reports
    except Exception:
        for filename in created_files:
            default_storage.delete(filename)
        raise
