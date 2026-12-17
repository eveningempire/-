"""Shared roles for telemetry CSV columns; labels never become model inputs."""
from __future__ import annotations

import re


def timestamp_scale(column: str) -> float:
    """Recognize recorder time headers and convert declared units to seconds."""
    name = str(column).strip().casefold()
    match = re.fullmatch(r'(?:time|timestamp|t|时间|时间戳)\s*[（(\[]\s*(s|sec|秒|ms|毫秒|us|μs|微秒|min|分钟|h|小时)\s*[）)\]]', name)
    unit = match.group(1) if match else 's'
    return {'ms': .001, '毫秒': .001, 'us': .000001, 'μs': .000001,
            '微秒': .000001, 'min': 60., '分钟': 60., 'h': 3600., '小时': 3600.}.get(unit, 1.)


def normalized_column(column: str) -> str:
    return re.sub(r"[\s_\-]+", "", str(column)).casefold()


def column_role(column: str) -> str:
    name = normalized_column(column)
    if name in {"time", "timestamp", "t", "时间", "时间戳"} or re.fullmatch(
            r'(?:time|timestamp|t|时间|时间戳)\s*[（(\[]\s*(?:s|sec|秒|ms|毫秒|us|μs|微秒|min|分钟|h|小时)\s*[）)\]]', str(column).strip().casefold()):
        return "timestamp"
    if name == "faultflag":
        return "fault_label"
    return "parameter"


def column_roles(columns) -> dict:
    columns = list(columns)
    return {
        "time_column": next((name for name in columns if column_role(name) == "timestamp"), None),
        "fault_flag_column": next((name for name in columns if column_role(name) == "fault_label"), None),
        "parameter_columns": [name for name in columns if column_role(name) == "parameter"],
        "column_roles": {name: column_role(name) for name in columns},
    }


def timestamp_value(row: dict, fallback):
    column = next((name for name in row if column_role(name) == "timestamp"), None)
    return float(row[column]) * timestamp_scale(column) if column is not None else fallback
