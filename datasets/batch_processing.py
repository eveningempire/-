"""Streaming helpers for importing and validating large PHM data files.

The functions in this module deliberately use the Python standard library (and
openpyxl's read-only mode for XLSX) so they are usable in the offline delivery.
They inspect a file without loading all rows into memory and return a stable
report that can be consumed by the UI and by later algorithm stages.
"""
from __future__ import annotations

import csv
import io
import json
import math
from collections import Counter
from itertools import chain, islice
from pathlib import Path
from typing import Any, Iterable, Iterator

from .schema import column_roles


# Plain text telemetry files use the same header/row contract as CSV.  Keeping
# them in the common reader lets the upload API accept files exported by field
# equipment without requiring a manual rename first.
SUPPORTED_SUFFIXES = {".csv", ".txt", ".data", ".json", ".jsonl", ".ndjson", ".xlsx"}
MAX_COLUMNS = 2002
SAMPLE_ROWS = 20


def normalize_text_upload(uploaded):
    """Return a UTF-8 CSV ContentFile for TXT/DATA telemetry uploads.

    Field exports are often comma, semicolon, tab or pipe separated.  The
    normalized file gives downstream algorithms one stable CSV contract while
    ordinary CSV uploads remain untouched.
    """
    from django.core.files.base import ContentFile
    name = getattr(uploaded, "name", "telemetry.txt") or "telemetry.txt"
    suffix = Path(name).suffix.lower()
    if suffix not in {".txt", ".data"}:
        return uploaded, name
    csv_name = f"{Path(name).stem}.csv"
    raw = uploaded.read()
    if hasattr(uploaded, "seek"):
        uploaded.seek(0)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Laboratory recorders commonly use GBK/GB18030 for unit headers (℃).
        text = raw.decode('gb18030')
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        # Some flight recorders export whitespace-separated text without a
        # delimiter declaration. Convert runs of spaces to commas when the
        # first non-empty lines have a stable field count.
        lines = list(islice((line.split() for line in io.StringIO(text) if line.strip()), 5))
        counts = [len(line) for line in lines]
        if len(counts) >= 2 and len(set(counts)) == 1 and counts[0] > 1:
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            # str.split handles recorder whitespace in C. Avoid a regex and
            # several Python string/list copies for every sample.
            writer.writerows(line.split() for line in io.StringIO(text) if line.strip())
            normalized = ContentFile(output.getvalue().encode("utf-8-sig")); normalized.name = csv_name
            return normalized, csv_name
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect=dialect)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerows(reader)
    normalized = ContentFile(output.getvalue().encode("utf-8-sig"))
    normalized.name = csv_name
    return normalized, csv_name


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _finite_number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _infer_metadata(name: str, columns: list[str]) -> dict[str, str]:
    """Infer useful PHM labels while keeping explicit user metadata optional."""
    text = f"{name} {' '.join(columns)}".lower()
    result: dict[str, str] = {}
    system_terms = {
        "推进": "推进系统", "propulsion": "推进系统", "动力": "动力系统",
        "power": "电源系统", "电源": "电源系统", "热控": "热控系统",
        "thermal": "热控系统", "姿态": "姿态控制系统", "attitude": "姿态控制系统",
    }
    for term, label in system_terms.items():
        if term in text:
            result["system"] = label
            break
    component_terms = {
        "pressure": "压力测点", "temperature": "温度测点", "pump": "泵",
        "valve": "阀门", "battery": "蓄电池", "涡轮": "涡轮", "泵": "泵",
        "阀": "阀门", "传感器": "传感器",
    }
    for term, label in component_terms.items():
        if term in text:
            result["component"] = label
            break
    fault_terms = {
        "leak": "泄漏", "泄漏": "泄漏", "pressure_drop": "压力下降",
        "温升": "温度升高", "overheat": "温度升高", "偏置": "传感器偏置",
        "fault": "故障数据", "故障": "故障数据",
    }
    for term, label in fault_terms.items():
        if term in text:
            result["fault_type"] = label
            break
    return result


def _csv_rows(path: Path) -> tuple[list[str], Iterator[dict[str, Any]]]:
    handle = path.open("r", encoding="utf-8-sig", newline="")
    sample = handle.read(8192)
    handle.seek(0)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(handle, dialect=dialect)
    columns = [(_text(x) or f"column_{i + 1}") for i, x in enumerate(reader.fieldnames or [])]
    if len(columns) > MAX_COLUMNS:
        handle.close()
        raise ValueError(f"列数超过上限 {MAX_COLUMNS}")

    def iterator() -> Iterator[dict[str, Any]]:
        try:
            for row in reader:
                yield {columns[i]: row.get(reader.fieldnames[i]) if reader.fieldnames else None for i in range(len(columns))}
        finally:
            handle.close()
    return columns, iterator()


def _json_rows(path: Path) -> tuple[list[str], Iterator[dict[str, Any]]]:
    if path.suffix.lower() in {".jsonl", ".ndjson"}:
        def lines() -> Iterator[dict[str, Any]]:
            with path.open("r", encoding="utf-8-sig") as handle:
                for line_number, line in enumerate(handle, 1):
                    if not line.strip():
                        continue
                    value = json.loads(line)
                    if not isinstance(value, dict):
                        raise ValueError(f"第 {line_number} 行不是对象")
                    yield value
        iterator = lines()
        first = next(iterator, None)
        if first is None:
            return [], iter(())
        columns = list(first)[:MAX_COLUMNS]
        return columns, chain([first], iterator)
    with path.open("r", encoding="utf-8-sig") as handle:
        value = json.load(handle)
    if isinstance(value, dict):
        value = value.get("rows", value.get("data", [value]))
    if not isinstance(value, list):
        raise ValueError("JSON 顶层必须是对象数组")
    rows = (row for row in value if isinstance(row, dict))
    first = next(rows, None)
    if first is None:
        return [], iter(())
    columns = list(first)[:MAX_COLUMNS]
    return columns, chain([first], rows)


def _xlsx_rows(path: Path) -> tuple[list[str], Iterator[dict[str, Any]]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("XLSX 读取依赖 openpyxl,当前运行环境未安装") from exc
    workbook = load_workbook(path, read_only=True, data_only=True)
    sheet = workbook.active
    row_iter = sheet.iter_rows(values_only=True)
    header = next(row_iter, None)
    columns = [_text(value) or f"column_{i + 1}" for i, value in enumerate(header or ())]
    if len(columns) > MAX_COLUMNS:
        workbook.close()
        raise ValueError(f"列数超过上限 {MAX_COLUMNS}")

    def iterator() -> Iterator[dict[str, Any]]:
        try:
            for values in row_iter:
                yield {columns[i]: values[i] if i < len(values) else None for i in range(len(columns))}
        finally:
            workbook.close()
    return columns, iterator()


def iter_rows(path: str | Path) -> tuple[list[str], Iterator[dict[str, Any]]]:
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    if suffix in {".csv", ".txt", ".data"}:
        return _csv_rows(file_path)
    if suffix in {".json", ".jsonl", ".ndjson"}:
        return _json_rows(file_path)
    if suffix == ".xlsx":
        return _xlsx_rows(file_path)
    raise ValueError(f"不支持的文件格式 {suffix or '(无扩展名)'}，支持 CSV、TXT、DATA、JSON、JSONL、XLSX")


def _numeric_csv_report(path: Path, display_name: str | None):
    """Validate numeric CSVs in bounded C-parser chunks, with exact float parsing.

    Mixed, missing, malformed and non-finite data use the general reader so its
    detailed warning semantics remain unchanged. This is the common fast path
    for normalized laboratory telemetry, not a reduced validation sample.
    """
    import numpy as np
    import pandas as pd

    with path.open('r', encoding='utf-8-sig', newline='') as handle:
        try:
            dialect = csv.Sniffer().sniff(handle.read(8192), delimiters=',;\t|')
        except csv.Error:
            dialect = csv.excel
        handle.seek(0)
        reader = csv.reader(handle, dialect=dialect)
        columns = next(reader, [])
        if (not columns or len(columns) > MAX_COLUMNS or len(columns) != len(set(columns))
                or any(not column or column != column.strip() for column in columns)):
            return None
        sample = []
        for row in reader:
            if not row:
                continue
            if len(row) != len(columns):
                return None
            sample.append(dict(zip(columns, row)))
            if len(sample) == SAMPLE_ROWS:
                break
    roles = column_roles(columns)
    time_column, label_column = roles['time_column'], roles['fault_flag_column']
    row_count = time_order_errors = label_errors = 0
    time_start = time_end = first_fault_time = None
    fault_counts = Counter()
    try:
        with pd.read_csv(path, encoding='utf-8-sig', dialect=dialect, dtype=float,
                         keep_default_na=False, skip_blank_lines=False, float_precision='round_trip',
                         chunksize=max(1000, 100000 // len(columns))) as chunks:
            for frame in chunks:
                if (list(frame.columns) != columns or not isinstance(frame.index, pd.RangeIndex)
                        or not np.isfinite(frame.to_numpy()).all()):
                    return None
                row_count += len(frame)
                times = frame[time_column].to_numpy() if time_column else None
                if times is not None and len(times):
                    time_order_errors += int(np.count_nonzero(np.diff(times) <= 0))
                    if time_end is not None:
                        time_order_errors += int(times[0] <= time_end)
                    if time_start is None:
                        time_start = float(times[0])
                    time_end = float(times[-1])
                if label_column:
                    flags = frame[label_column].to_numpy()
                    label_errors += int(np.count_nonzero(~np.isin(flags, [0, 1])))
                    for flag in (0, 1):
                        count = int(np.count_nonzero(flags == flag))
                        if count:
                            fault_counts[str(flag)] += count
                    if first_fault_time is None and times is not None:
                        indices = np.flatnonzero(flags == 1)
                        if len(indices):
                            first_fault_time = float(times[indices[0]])
    except (ValueError, pd.errors.ParserError):
        return None
    if not row_count:
        return None
    quality = 'warning' if time_order_errors or label_errors else 'valid'
    return {
        'file_name': display_name or path.name, 'format': 'csv', 'size_bytes': path.stat().st_size,
        'row_count': row_count, 'columns': columns, 'numeric_columns': columns, **roles,
        'numeric_parameter_columns': roles['parameter_columns'],
        'time_summary': {'start': time_start, 'end': time_end, 'non_increasing_count': time_order_errors},
        'fault_label_summary': {'counts': dict(fault_counts), 'first_fault_time': first_fault_time, 'invalid_count': label_errors},
        'missing_values': {}, 'invalid_values': {}, 'missing_value_count': 0, 'invalid_value_count': 0,
        'quality_status': quality,
        'quality_message': '可用于算法处理' if quality == 'valid' else '存在缺失、非数值字段、时间顺序或标签问题，请复核',
        'inferred_metadata': _infer_metadata(display_name or path.name, columns), 'sample': sample,
    }


def inspect_file(path: str | Path, *, display_name: str | None = None, fast_numeric: bool = True) -> dict[str, Any]:
    """Return a bounded-memory quality and classification report."""
    file_path = Path(path)
    if fast_numeric and file_path.suffix.lower() == '.csv':
        report = _numeric_csv_report(file_path, display_name)
        if report is not None:
            return report
    columns, rows = iter_rows(file_path)
    roles = column_roles(columns)
    time_column, label_column = roles['time_column'], roles['fault_flag_column']
    time_start = time_end = previous_time = first_fault_time = None
    time_order_errors = label_errors = 0
    fault_counts = Counter()
    missing = Counter()
    invalid = Counter()
    numeric = Counter()
    sample: list[dict[str, Any]] = []
    row_count = 0
    for row in rows:
        row_count += 1
        if len(sample) < SAMPLE_ROWS:
            sample.append(row)
        for column in columns:
            value = row.get(column)
            if _text(value) == "":
                missing[column] += 1
            elif _finite_number(value):
                numeric[column] += 1
            elif column.lower() not in {"name", "label", "fault", "fault_type", "system", "component"}:
                invalid[column] += 1
        time_value = None
        if time_column and _finite_number(row.get(time_column)):
            time_value = float(row[time_column])
            if previous_time is not None and time_value <= previous_time:
                time_order_errors += 1
            if time_start is None:
                time_start = time_value
            time_end = previous_time = time_value
        if label_column:
            value = row.get(label_column)
            if _finite_number(value) and float(value) in (0, 1):
                flag = int(float(value))
                fault_counts[str(flag)] += 1
                if flag == 1 and first_fault_time is None and time_value is not None:
                    first_fault_time = time_value
            else:
                label_errors += 1
    numeric_columns = [column for column in columns if numeric[column] > 0]
    missing_total = sum(missing.values())
    invalid_total = sum(invalid.values())
    quality = "error" if row_count == 0 or not columns else "warning" if missing_total or invalid_total or time_order_errors or label_errors else "valid"
    return {
        "file_name": display_name or file_path.name,
        "format": file_path.suffix.lower().lstrip("."),
        "size_bytes": file_path.stat().st_size,
        "row_count": row_count,
        "columns": columns,
        "numeric_columns": numeric_columns,
        **roles,
        "numeric_parameter_columns": [column for column in roles['parameter_columns'] if column in numeric_columns],
        "time_summary": {"start": time_start, "end": time_end, "non_increasing_count": time_order_errors},
        "fault_label_summary": {"counts": dict(fault_counts), "first_fault_time": first_fault_time, "invalid_count": label_errors},
        "missing_values": dict(missing),
        "invalid_values": dict(invalid),
        "missing_value_count": missing_total,
        "invalid_value_count": invalid_total,
        "quality_status": quality,
        "quality_message": "可用于算法处理" if quality == "valid" else "存在缺失、非数值字段、时间顺序或标签问题，请复核" if quality == "warning" else "文件为空或没有表头",
        "inferred_metadata": _infer_metadata(display_name or file_path.name, columns),
        "sample": sample,
    }
