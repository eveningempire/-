"""Auditable telemetry cleanup applied to new uploads, never to existing data."""
from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation
import io
import json
from pathlib import Path
import re

from django.core.files.base import ContentFile

from .schema import column_roles, column_role

DEFAULTS = {'enabled': True, 'hex_policy': 'exclude_file', 'minimum_rows': 3}
MAX_EXAMPLES = 20


class UploadExcluded(ValueError):
    def __init__(self, report):
        self.report = report
        super().__init__(report['reason'])


class CleaningImportError(ValueError):
    def __init__(self, message, reports):
        self.reports = reports
        super().__init__(message)


def options(value=None):
    if isinstance(value, str):
        value = json.loads(value)
    if value is None:
        value = {}
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise ValueError('上传清洗配置无效')
    result = {**DEFAULTS, **value}
    if not isinstance(result['enabled'], bool):
        raise ValueError('enabled 必须为布尔值')
    if result['hex_policy'] not in {'exclude_file', 'exclude_rows'}:
        raise ValueError('十六进制处理支持整文件排除或按行过滤')
    if isinstance(result['minimum_rows'], bool) or result['minimum_rows'] not in (2, 3, 8):
        raise ValueError('最少有效采样数支持 2、3 或 8')
    return result


def number(value):
    text = str(value).strip()
    # Accept decimal/scientific numeric text only. Never reinterpret binary codes.
    if not re.fullmatch(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?', text):
        raise ValueError('非十进制有限数值')
    try:
        result = Decimal(text)
        if not result.is_finite() or not (-1.7976931348623157e308 <= float(result) <= 1.7976931348623157e308):
            raise ValueError('非有限数值')
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError('无效数值') from exc
    return result


def _decode(raw):
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        return raw.decode('utf-16'), 'utf-16'
    try:
        return raw.decode('utf-8-sig'), 'utf-8'
    except UnicodeDecodeError:
        return raw.decode('gb18030'), 'gb18030'


def _rows(text):
    sample = '\n'.join(text.splitlines()[:30])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=',;\t|')
        return list(csv.reader(io.StringIO(text), dialect=dialect))
    except csv.Error:
        # Sniffer fails on files containing malformed rows. Explicit separators
        # are still honored so malformed records cannot shift parameter columns.
        first = next((line for line in text.splitlines() if line.strip()), '')
        separator = next((char for char in (',', ';', '\t', '|') if char in first), None)
        if separator:
            return list(csv.reader(io.StringIO(text), delimiter=separator))
        return [line.split() for line in text.splitlines()]


def clean_bytes(raw, name, policy=None):
    policy = options(policy)
    report = {'file_name': name, 'status': 'cleaned', 'policy': policy,
              'input_rows': 0, 'output_rows': 0, 'invalid_rows': 0,
              'blank_rows': 0, 'hex_rows': 0, 'duplicate_rows': 0,
              'conflicting_rows': 0, 'conflicting_timestamps': 0,
              'reordered': False, 'header_inferred': False, 'examples': []}

    def exclude(reason):
        report.update(status='excluded', reason=reason)
        raise UploadExcluded(report)

    try:
        text, report['encoding'] = _decode(raw)
    except UnicodeError:
        exclude('文本编码无法识别，已排除该文件')
    if not text.strip():
        exclude('空文件，没有有效采样')
    if policy['hex_policy'] == 'exclude_file' and re.search(r'0[xX]', text):
        exclude('文件含 0x/0X 十六进制标记，按甲方规则整文件排除')
    try:
        rows = _rows(text)
    except csv.Error as exc:
        exclude(f'文本分隔格式无法读取：{exc}')
    first = next((index for index, row in enumerate(rows) if row and any(str(v).strip() for v in row)), None)
    if first is None:
        exclude('空文件，没有有效采样')
    header = [str(v).strip() for v in rows[first]]
    try:
        for token in header:
            number(token)
        numeric_header = len(header) >= 2
    except ValueError:
        numeric_header = False
    if numeric_header:
        report['header_inferred'] = True
        header = ['time', Path(name).stem] if len(header) == 2 else ['time'] + [f'value_{i}' for i in range(1, len(header))]
        data_start = first
    else:
        data_start = first + 1
    if len(header) < 2 or any(not column for column in header) or len(set(header)) != len(header):
        exclude('列名为空、重复或缺少参数列')
    from .batch_processing import MAX_COLUMNS
    if len(header) > MAX_COLUMNS:
        exclude(f'文件列数超过上限 {MAX_COLUMNS}，请拆分测点列后上传')
    times = [i for i, column in enumerate(header) if column_role(column) == 'timestamp']
    if len(times) != 1:
        exclude('需要唯一时间戳列；无表头时仅自动识别纯数值列')
    time_index = times[0]
    label_index = next((i for i, column in enumerate(header) if column_role(column) == 'fault_label'), None)
    valid = []

    def sample(line, reason):
        if len(report['examples']) < MAX_EXAMPLES:
            report['examples'].append({'line': line, 'reason': reason})

    for index, row in enumerate(rows[data_start:], data_start + 1):
        if not row or not any(str(v).strip() for v in row):
            report['blank_rows'] += 1
            continue
        report['input_rows'] += 1
        row = [str(v).strip() for v in row]
        if any(re.search(r'0[xX]', value) for value in row):
            report['hex_rows'] += 1
            report['invalid_rows'] += 1
            sample(index, '含十六进制标记')
            continue
        if len(row) != len(header):
            report['invalid_rows'] += 1
            sample(index, '字段数量与表头不同')
            continue
        try:
            values = tuple(number(v) for v in row)
            if label_index is not None and values[label_index] not in (0, 1):
                raise ValueError('FaultFlag 只能为 0 或 1')
        except ValueError as exc:
            report['invalid_rows'] += 1
            sample(index, str(exc))
            continue
        valid.append((float(values[time_index]), values, row, index))
    if not valid:
        exclude('过滤后没有有效的十进制采样行')
    # Python's stable sort moves complete records; negative times and origin stay intact.
    ordered = sorted(valid, key=lambda item: item[0])
    report['reordered'] = [item[3] for item in ordered] != [item[3] for item in valid]
    output = []
    pos = 0
    while pos < len(ordered):
        end = pos + 1
        while end < len(ordered) and ordered[end][0] == ordered[pos][0]:
            end += 1
        group = ordered[pos:end]
        if any(item[1] != group[0][1] for item in group[1:]):
            report['conflicting_timestamps'] += 1
            report['conflicting_rows'] += len(group)
            sample(group[0][3], '同一时间戳对应不同值，整组排除')
        else:
            output.append(group[0][2])
            report['duplicate_rows'] += len(group) - 1
        pos = end
    report['output_rows'] = len(output)
    report['removed_rows'] = report['input_rows'] - len(output)
    if len(output) < policy['minimum_rows']:
        exclude(f'过滤去重后有效采样不足 {policy["minimum_rows"]} 行（剩余 {len(output)} 行）')
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(header)
    writer.writerows(output)
    report.update(columns=header, time_column=header[time_index],
                  time_start=output[0][time_index], time_end=output[-1][time_index],
                  reason='已过滤无效行、稳定排序并处理重复时间')
    content = ContentFile(stream.getvalue().encode('utf-8-sig'), name=Path(name).stem+'.csv')
    return content, report


def prepare_upload(uploaded, policy=None):
    """Return normalized content, an audit report, and exact original bytes.

    Existing CSV/JSON/XLSX behavior is preserved unless cleanup was explicitly
    requested. TXT/DATA new uploads use the customer-approved default policy.
    """
    from .batch_processing import normalize_text_upload
    suffix = Path(uploaded.name).suffix.lower()
    active = options(policy) if policy is not None or suffix in {'.txt', '.data'} else {'enabled': False}
    if not active['enabled'] or suffix not in {'.txt', '.data', '.csv'}:
        normalized, _ = normalize_text_upload(uploaded)
        return normalized, None, None
    uploaded.seek(0)
    raw = uploaded.read()
    uploaded.seek(0)
    normalized, report = clean_bytes(raw, uploaded.name, active)
    return normalized, report, raw


def aggregate(reports):
    accepted = [item for item in reports if item.get('status') in {'cleaned', 'unchanged'}]
    skipped = [item for item in reports if item.get('status') == 'excluded']
    return {'enabled': True, 'file_count': len(reports), 'accepted_files': len(accepted),
            'excluded_files': len(skipped), 'reordered_files': sum(bool(item.get('reordered')) for item in accepted),
            'removed_rows': sum(item.get('removed_rows', 0) for item in accepted),
            'output_rows': sum(item.get('output_rows', 0) for item in accepted),
            'hex_policy': 'exclude_file' if not reports else reports[0].get('policy', {}).get('hex_policy', 'exclude_file'),
            'note': '清洗后的文件参与合并；排除文件未参与计算。原始上传文件可单独下载。'}
