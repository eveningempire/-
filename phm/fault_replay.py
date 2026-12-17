import json
import math
import hashlib
import csv
import io
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt

from .models import FaultEvent, FaultReplay, TelemetrySession
from datasets.models import Dataset
from datasets.batch_processing import inspect_file
from datasets.schema import column_roles


ASSET_SCENARIOS = {
    "m1": ("磨损退化一级", "轴承与转动部件", "warning"),
    "m2": ("磨损退化二级", "轴承与转动部件", "warning"),
    "m3": ("磨损退化三级", "轴承与转动部件", "critical"),
    "r1": ("润滑退化一级", "润滑与摩擦副", "warning"),
    "r2": ("润滑退化二级", "润滑与摩擦副", "warning"),
    "r3": ("润滑退化三级", "润滑与摩擦副", "critical"),
    "z1": ("综合退化一级", "电机与控制链路", "warning"),
    "z2": ("综合退化二级", "电机与控制链路", "warning"),
    "z3": ("综合退化三级", "电机与控制链路", "critical"),
}


def _asset_directory():
    frontend = Path(settings.BASE_DIR) / "frontend"
    source = frontend / "public" / "simulation-data"
    return source if source.is_dir() else frontend / "dist" / "simulation-data"


def _ensure_asset_events():
    """Import the bundled 500-point simulation curves once for fault replay."""
    directory = _asset_directory()
    if not directory.exists():
        return 0
    User = get_user_model()
    owner = User.objects.filter(is_superuser=True).order_by("id").first() or User.objects.order_by("id").first()
    if owner is None:
        owner = User.objects.create_user(username="simulation-assets", password=None)
    created = 0
    for path in sorted(directory.glob("plot_??_ds20.json")):
        code = path.stem.replace("plot_", "").replace("_ds20", "")
        if code not in ASSET_SCENARIOS:
            continue
        source_key = f"simulation-asset:{path.name}"
        if FaultEvent.objects.filter(diagnosis__source_key=source_key).exists():
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        times, currents, voltages = payload.get("days_short", []), payload.get("I", []), payload.get("V", [])
        count = min(len(times), len(currents), len(voltages))
        if count < 2:
            continue
        name, target, severity = ASSET_SCENARIOS[code]
        normalized_times = [round(float(times[i]), 6) for i in range(count)]
        with transaction.atomic():
            session = TelemetrySession.objects.create(
                name=f"仿真资产 · {name}", created_by=owner,
                token_hash=hashlib.sha256(source_key.encode()).hexdigest(),
                columns=["time", "current", "voltage"],
            )
            session.samples.bulk_create([
                session.samples.model(session=session, values={
                    "time": normalized_times[i],
                    "current": round(float(currents[i]), 8),
                    "voltage": round(float(voltages[i]), 8),
                }) for i in range(count)
            ], batch_size=500)
            FaultEvent.objects.create(
                session=session, name=name, severity=severity, isolation_target=target,
                start_time=normalized_times[0], end_time=normalized_times[-1],
                diagnosis={"source_key": source_key, "source_file": path.name,
                           "source_csv": payload.get("csv") or path.name, "sample_count": count,
                           "downsample": payload.get("downsample", 20), "asset_code": code},
            )
            created += 1
    return created


@lru_cache(maxsize=1)
def _manifest_records(path, modified):
    payload = json.loads(Path(path).read_text(encoding='utf-8'))
    return {entry['dataset_id']: entry for entry in payload['files']}


def _ensure_dataset_events():
    """Expose data-management CSV datasets as replayable persisted events."""
    created = 0
    User = get_user_model()
    owner = User.objects.filter(is_superuser=True).order_by("id").first() or User.objects.order_by("id").first()
    if owner is None:
        owner = User.objects.create_user(username="dataset-assets", password=None)
    manifest_path = Path(settings.MEDIA_ROOT) / 'datasets' / 'simulate_data_+1' / 'import_manifest.json'
    manifest = _manifest_records(str(manifest_path), manifest_path.stat().st_mtime_ns) if manifest_path.is_file() else {}
    registered = {event.diagnosis.get('source_key'): event for event in FaultEvent.objects.all()}
    for dataset in Dataset.objects.exclude(file="").order_by("id"):
        if dataset.component == "派生参数" or dataset.batch_role == 'member' or dataset.batch_info.get('stale'):
            continue
        source_key = f"dataset:{dataset.pk}"
        if source_key in registered:
            if dataset.batch_role == 'merged':
                event = registered[source_key]
                event.name = dataset.name
                event.start_time, event.end_time = dataset.batch_info['time_start'], dataset.batch_info['time_end']
                event.diagnosis.update({'sample_count': dataset.batch_info['row_count'], 'batch_key': dataset.batch_key,
                                        'batch_label': dataset.batch_label})
                event.save(update_fields=['name', 'start_time', 'end_time', 'diagnosis'])
            entry = manifest.get(dataset.pk)
            event = registered[source_key]
            if entry and entry['file'] == dataset.file.name and not event.diagnosis.get('file_backed'):
                event.diagnosis.update({
                    'file_backed': True, 'time_column': entry['time_column'],
                    'fault_flag_column': entry['fault_flag_column'],
                    'parameter_columns': entry['parameter_columns'],
                    'fault_label_summary': entry['fault_label_summary'],
                    'injection_time': dataset.injection_time,
                })
                event.save(update_fields=['diagnosis'])
            continue
        try:
            report = manifest.get(dataset.pk)
            if report is None or report['file'] != dataset.file.name:
                report = inspect_file(dataset.file.path)
            if report['row_count'] < 2:
                continue
            time_field = report['time_column']
            columns = ['time'] + [f for f in report['columns'] if f != time_field]
            start = report['time_summary']['start'] if time_field else 0
            end = report['time_summary']['end'] if time_field else report['row_count'] - 1
            if start is None or end is None:
                continue
            with transaction.atomic():
                session = TelemetrySession.objects.create(
                    name=f"数据管理 · {dataset.name}", created_by=owner,
                    token_hash=hashlib.sha256(source_key.encode()).hexdigest(), columns=columns,
                )
                FaultEvent.objects.create(
                    session=session, name=dataset.name or f"数据集 {dataset.pk}",
                    severity="critical" if dataset.fault_type else "warning",
                    isolation_target=dataset.component or dataset.system or "",
                    start_time=start, end_time=end,
                    diagnosis={"source_key": source_key, "dataset_id": dataset.pk,
                               "source_csv": dataset.name, "sample_count": report['row_count'],
                               "file_backed": True, 'time_column': time_field,
                               'fault_flag_column': report['fault_flag_column'],
                               'parameter_columns': report['parameter_columns'],
                               'fault_label_summary': report['fault_label_summary'],
                               'injection_time': dataset.injection_time,
                               "system": dataset.system, "component": dataset.component,
                               "fault_type": dataset.fault_type},
                )
                created += 1
        except (OSError, UnicodeError, ValueError, csv.Error):
            continue
    return created


def _event(x):
    return {"id": str(x.id), "session_id": str(x.session_id), "alarm_id": x.alarm_id,
            "name": x.name, "severity": x.severity, "isolation_target": x.isolation_target,
            "start_time": x.start_time, "end_time": x.end_time, "diagnosis": x.diagnosis,
            "dataset_id": (x.diagnosis or {}).get("dataset_id"),
            "source_type": "data-management" if (x.diagnosis or {}).get("dataset_id") else "unknown",
            "created_at": x.created_at}


def _replay(x):
    return {"id": str(x.id), "event_id": str(x.event_id), "window_start": x.window_start,
            "window_end": x.window_end, "current_time": x.current_time,
            "speed": x.speed, "state": x.state, "updated_at": x.updated_at}


def _number(value, name):
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是有限数值") from exc
    if not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数值")
    return value


def _csv_curve(event, start, end):
    dataset = get_object_or_404(Dataset, pk=event.diagnosis['dataset_id'])
    from datasets.batches import input_path
    if dataset.batch_info.get('stale'):
        raise ValueError('批次原始文件已变化，请先重新合并')
    stride = max(1, math.ceil(event.diagnosis.get('sample_count', 0) / 2000))
    rows, count, last, previous = [], 0, None, None
    with open(input_path(dataset, event.diagnosis.get('source_id')), 'rb') as raw, io.TextIOWrapper(raw, encoding='utf-8-sig', newline='') as text:
        reader = csv.DictReader(text)
        roles = column_roles(reader.fieldnames or [])
        time_field, label_field = roles['time_column'], roles['fault_flag_column']
        columns = ['time'] + [f for f in reader.fieldnames if f != time_field]
        for index, row in enumerate(reader):
            try:
                timestamp = float(row[time_field]) if time_field else float(index)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(timestamp) or not start <= timestamp <= end:
                continue
            sample = {'time': timestamp}
            for field in columns[1:]:
                try:
                    value = float(row[field])
                    sample[field] = value if math.isfinite(value) else None
                except (TypeError, ValueError):
                    sample[field] = None
            boundary = previous is not None and label_field and previous.get(label_field) != sample.get(label_field)
            if boundary and (not rows or rows[-1] is not previous):
                rows.append(previous)
            if count % stride == 0 or boundary:
                rows.append(sample)
            count += 1
            previous = last = sample
    if last is not None and (not rows or rows[-1] is not last):
        rows.append(last)
    return rows, columns, count, stride


def _curve(event, start, end):
    if event.diagnosis.get('file_backed'):
        rows, columns, count, stride = _csv_curve(event, start, end)
    else:
        rows = [sample.values for sample in event.session.samples.order_by("id")
                if isinstance(sample.values.get("time"), (int, float)) and start <= sample.values["time"] <= end]
        columns = event.session.columns or (list(rows[0]) if rows else [])
        count, stride = len(rows), 1
    series = {key: [[row["time"], row.get(key)] for row in rows]
              for key in column_roles(columns)['parameter_columns']}
    return {"columns": columns, **column_roles(columns), "rows": rows, "series": series, "count": count, 'display_count': len(rows), 'sample_stride': stride}


@csrf_exempt
def events(request):
    if request.method == "GET":
        try:
            _ensure_dataset_events()
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            # Existing dataset-backed events remain usable if an optional CSV is malformed.
            pass
        # Replay is deliberately limited to datasets registered in 数据管理.
        # This prevents bundled demo curves and realtime-only events from being
        # presented as project database replay sources.
        dataset_ids = {str(dataset.pk) for dataset in Dataset.objects.exclude(component="派生参数").exclude(batch_role='member') if not dataset.batch_info.get('stale')}
        query = FaultEvent.objects.select_related("session", "alarm").order_by("-created_at")
        query = [event for event in query if str((event.diagnosis or {}).get("dataset_id")) in dataset_ids and not event.diagnosis.get('source_id')]
        if request.GET.get("session_id"):
            query = [event for event in query if str(event.session_id) == request.GET["session_id"]]
        results = [_event(x) for x in query]
        return JsonResponse({"ok": True, "count": len(results), "results": results})
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "仅支持 GET/POST"}, status=405)
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
        session = TelemetrySession.objects.get(pk=body["session_id"])
        start = _number(body["start_time"], "start_time")
        end = _number(body.get("end_time", start), "end_time")
        if end < start:
            raise ValueError("end_time 不能早于 start_time")
        event = FaultEvent.objects.create(session=session, name=body["name"],
            severity=body.get("severity", "warning"), isolation_target=body.get("isolation_target", ""),
            start_time=start, end_time=end, diagnosis=body.get("diagnosis", {}))
        return JsonResponse({"ok": True, "event": _event(event)}, status=201)
    except (KeyError, ValueError, TypeError, json.JSONDecodeError, TelemetrySession.DoesNotExist) as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)


def event_detail(request, event_id):
    event = get_object_or_404(FaultEvent.objects.select_related("session", "alarm"), pk=event_id)
    try:
        start = _number(request.GET.get("start", event.start_time), "start")
        end = _number(request.GET.get("end", event.end_time if event.end_time is not None else event.start_time), "end")
        if end < start:
            raise ValueError("end 不能早于 start")
        return JsonResponse({"ok": True, "event": _event(event), "curve": _curve(event, start, end)})
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)


@csrf_exempt
def create_replay(request, event_id):
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "仅支持 POST"}, status=405)
    event = get_object_or_404(FaultEvent, pk=event_id)
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
        start = _number(body.get("start", event.start_time), "start")
        end = _number(body.get("end", event.end_time if event.end_time is not None else event.start_time), "end")
        speed = _number(body.get("speed", 1), "speed")
        if end < start or not 0.1 <= speed <= 100:
            raise ValueError("时间窗口无效,倍速必须在 0.1 到 100 之间")
        replay = FaultReplay.objects.create(event=event, window_start=start, window_end=end, current_time=start, speed=speed)
        return JsonResponse({"ok": True, "replay": _replay(replay), "curve": _curve(event, start, end)}, status=201)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)


@csrf_exempt
def replay_control(request, replay_id):
    replay = get_object_or_404(FaultReplay.objects.select_related("event__session"), pk=replay_id)
    if request.method == "GET":
        return JsonResponse({"ok": True, "replay": _replay(replay), "curve": _curve(replay.event, replay.window_start, replay.current_time)})
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "仅支持 GET/POST"}, status=405)
    try:
        body, action = json.loads(request.body.decode("utf-8") or "{}"), None
        action = body.get("action")
        if action == "play": replay.state = "playing"
        elif action == "pause": replay.state = "paused"
        elif action == "restart": replay.current_time, replay.state = replay.window_start, "paused"
        elif action == "seek": replay.current_time = min(replay.window_end, max(replay.window_start, _number(body.get("time"), "time")))
        elif action == "speed":
            speed = _number(body.get("speed"), "speed")
            if not 0.1 <= speed <= 100: raise ValueError("倍速必须在 0.1 到 100 之间")
            replay.speed = speed
        elif action == "tick":
            if replay.state == "playing":
                elapsed = _number(body.get("elapsed", 1), "elapsed")
                if elapsed < 0: raise ValueError("elapsed 不能为负数")
                replay.current_time = min(replay.window_end, replay.current_time + elapsed * replay.speed)
                if replay.current_time >= replay.window_end: replay.state = "finished"
        else: raise ValueError("action 支持 play、pause、restart、seek、speed、tick")
        replay.save()
        return JsonResponse({"ok": True, "replay": _replay(replay), "curve": _curve(replay.event, replay.window_start, replay.current_time)})
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
