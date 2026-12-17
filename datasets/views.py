from rest_framework import viewsets,parsers
from rest_framework.permissions import IsAuthenticated
from phm_backend.permissions import PHMRolePermission
from django.http import FileResponse
import csv
from pathlib import Path
import mimetypes
from rest_framework.response import Response
from rest_framework.decorators import action
from django.db import transaction
import json
from .batch_processing import inspect_file, SUPPORTED_SUFFIXES, normalize_text_upload
from .models import Dataset
from .batches import batch_identity, merge_batch, import_batch_files, input_path, source_entry
from .upload_cleaning import prepare_upload, options as cleaning_options, UploadExcluded, CleaningImportError, aggregate
from phm.models import StructureNode


def _structure_node_id(value):
    if value in (None, ''):
        return None
    try:
        node = StructureNode.objects.get(pk=int(value), node_type='product')
    except (TypeError, ValueError, StructureNode.DoesNotExist) as exc:
        raise ValueError('结构节点必须是已登记的 PBS 单机产品') from exc
    return node.pk

class DatasetAdminPermission(PHMRolePermission):
    required_permission = 'manage_structure'

class DatasetViewSet(viewsets.ModelViewSet):
    queryset=Dataset.objects.order_by('-created_at'); parser_classes=[parsers.MultiPartParser,parsers.FormParser,parsers.JSONParser]
    def get_permissions(self):
        if self.action in ('create','destroy','update','partial_update','batch_import','folder_import','inspect','rebuild_batch'):
            return [IsAuthenticated(), DatasetAdminPermission()]
        return [IsAuthenticated()]
    def list(self,request,*a,**k):
        # Build a fresh queryset per request. Reusing the class-level queryset
        # can retain Django's result cache and make deleted datasets reappear.
        qs=Dataset.objects.select_related('structure_node').exclude(batch_role='member').order_by('-created_at')
        if request.GET.get('q'): qs=qs.filter(name__icontains=request.GET['q'])
        for key in ('source','fault_type','system','component','batch_key','batch_role'):
            if request.GET.get(key): qs=qs.filter(**{key:request.GET[key]})
        return Response([self.item(x) for x in qs])
    def retrieve(self,request,*a,**k):
        d=self.get_object(); item=self.item(d); item['size']=d.file.size if d.file else 0
        item['batch_info'] = {**d.batch_info, 'sources': [public_source(source) for source in d.batch_info.get('sources', [])]}
        item['batch_info'].pop('upload_audit', None)
        item['batch_info'].pop('original_upload', None)
        item['columns']=[]; item['preview']=[]
        if d.file:
            try:
                report = inspect_file(d.file.path, display_name=d.name)
                item['columns'] = report['columns']; item['preview'] = report['sample']; item['quality'] = {k: report[k] for k in ('row_count', 'numeric_columns', 'numeric_parameter_columns', 'time_column', 'fault_flag_column', 'parameter_columns', 'column_roles', 'time_summary', 'fault_label_summary', 'quality_status', 'quality_message')}
            except Exception: pass
        return Response(item)
    @action(detail=True, methods=['get'], url_path='cleaning-report')
    def cleaning_report(self, request, pk=None):
        dataset = self.get_object()
        audit = dataset.batch_info.get('upload_audit')
        if not audit:
            return Response({'detail': '该记录没有上传清洗报告'}, status=404)
        by_path = {item['source_path']: item for item in dataset.batch_info.get('sources', [])}
        records = []
        for item in audit['files']:
            source = by_path.get(item.get('source_path'), {})
            records.append(public_source({**item,
                **{key: source[key] for key in ('source_id', 'original_file') if source.get(key)}}))
        return Response({'summary': audit['summary'], 'files': records})

    @action(detail=True, methods=['get'], url_path='original')
    def original(self, request, pk=None):
        dataset = self.get_object()
        source_id = request.query_params.get('source_id')
        if source_id:
            records = dataset.batch_info.get('sources', []) + dataset.batch_info.get('upload_audit', {}).get('files', [])
            source = next((item for item in records if item.get('source_id') == source_id and item.get('original_file')), None)
        else:
            source = dataset.batch_info.get('original_upload')
        if not source or not source.get('original_file'):
            return Response({'detail': '原始上传文件不存在'}, status=404)
        from django.core.files.storage import default_storage
        name = Path(source.get('file_name') or source.get('name') or 'original.txt').name
        return FileResponse(default_storage.open(source['original_file'], 'rb'), as_attachment=True, filename=name)
    @action(detail=True, methods=['get'], url_path='download')
    def download(self, request, pk=None):
        d=self.get_object()
        if not d.file: return Response({'detail':'数据集没有文件'}, status=404)
        source_id = request.query_params.get('source_id')
        try:
            source = source_entry(d, source_id) if source_id else None
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=400)
        filename = source['name'] if source else d.name or Path(d.file.name).name or f'dataset-{d.pk}'
        suffix = Path(source['file'] if source else d.file.name).suffix or '.csv'
        filename = str(Path(filename).with_suffix(suffix))
        content_type = mimetypes.guess_type(filename)[0] or 'application/octet-stream'
        return FileResponse(open(input_path(d, source_id), 'rb'), as_attachment=True, filename=filename, content_type=content_type)
    @action(detail=True, methods=['get'], url_path='samples')
    def samples(self, request, pk=None):
        d = self.get_object()
        try:
            from itertools import islice
            from .batch_processing import iter_rows
            from .schema import column_roles
            if d.batch_role == 'merged' and d.batch_info.get('stale') and not request.query_params.get('source_id'):
                raise ValueError('批次原始文件已变化，请先在数据管理中重新合并')
            offset = int(request.query_params.get('offset', 0))
            limit = int(request.query_params.get('limit', 500))
            if offset < 0 or not 1 <= limit <= 1000:
                raise ValueError('offset 必须非负,limit 必须为 1 到 1000')
            columns, reader = iter_rows(input_path(d, request.query_params.get('source_id')))
            if not columns or len(columns) != len(set(columns)):
                raise ValueError('数据字段为空或重名')
            try:
                rows = list(islice(reader, offset, offset + limit + 1))
            finally:
                if hasattr(reader, 'close'): reader.close()
            source_id = request.query_params.get('source_id')
            timing = source_entry(d, source_id) if source_id else d.batch_info
            return Response({'columns': columns, **column_roles(columns), 'rows': rows[:limit],
                             'total_rows': timing.get('row_count'),
                             'time_start': timing.get('time_start'), 'time_end': timing.get('time_end'),
                             'sample_period': timing.get('sample_period'),
                             'signal_labels': {key: value['display_label'] for key, value in d.batch_info.get('signals', {}).items()},
                             'next_offset': offset + min(limit, len(rows)), 'has_more': len(rows) > limit})
        except (ValueError, OSError, UnicodeError, csv.Error) as exc:
            return Response({'detail': f'CSV 读取失败:{exc}'}, status=400)
    def create(self,request,*a,**k):
        uploaded = request.FILES.get('file')
        if not uploaded: return Response({'detail':'必须选择数据文件'}, status=400)
        if not uploaded.name.lower().endswith(tuple(SUPPORTED_SUFFIXES)):
            return Response({'detail':'支持 CSV、TXT、DATA、JSON、JSONL、XLSX 文件'}, status=400)
        try:
            structure_node_id = _structure_node_id(request.data.get('structure_node_id'))
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=400)
        try:
            policy = cleaning_options(request.data['cleaning']) if 'cleaning' in request.data else None
            normalized, cleanup, raw = prepare_upload(uploaded, policy)
            normalized_name = normalized.name
        except UploadExcluded as exc:
            return Response({'detail': exc.report['reason'], 'cleaning_reports': [exc.report]}, status=400)
        except (ValueError, UnicodeError) as exc:
            return Response({'detail': str(exc)}, status=400)
        fields = {x: request.data.get(x) for x in ['name','source','fault_type','injection_time','launch_number','degradation','system','component'] if request.data.get(x) is not None}
        fields.setdefault('name', normalized_name)
        original = None
        dataset = None
        try:
            with transaction.atomic():
                dataset = Dataset.objects.create(**fields, structure_node_id=structure_node_id, file=normalized)
                if cleanup:
                    from django.core.files.base import ContentFile
                    from django.core.files.storage import default_storage
                    original = default_storage.save(f'datasets/original_uploads/{dataset.pk}/{Path(uploaded.name).name}', ContentFile(raw))
                    dataset.batch_info = {'original_upload': {'original_file': original, 'file_name': uploaded.name},
                                          'upload_audit': {'summary': aggregate([cleanup]), 'files': [cleanup]},
                                          'import_summary': aggregate([cleanup])}
                    dataset.save(update_fields=['batch_info'])
        except Exception:
            from django.core.files.storage import default_storage
            if original: default_storage.delete(original)
            if dataset and dataset.file: default_storage.delete(dataset.file.name)
            raise
        return Response(self.item(dataset), status=201)

    @action(detail=False, methods=['post'], url_path='folder-import')
    def folder_import(self, request):
        """The selected folder is one acquisition; no batch inference."""
        from pathlib import PurePosixPath
        from uuid import uuid4
        files = request.FILES.getlist('files')
        if not files or len(files) > 2000:
            return Response({'detail': '请选择包含 1～2000 个数据文件的同批次文件夹'}, status=400)
        try:
            folder = str(request.data.get('folder_name', '')).strip()
            name = str(request.data.get('name', '')).strip() or folder
            if not folder or '/' in folder or '\\' in folder or folder in {'.', '..'}:
                raise ValueError('请选择一个同批次文件夹')
            if not name or len(name) > 200:
                raise ValueError('数据名称必须为 1～200 个字符')
            metadata = json.loads(request.data.get('metadata', '{}') or '{}')
            if not isinstance(metadata, dict):
                raise ValueError('文件目录信息无效')
            shared = {'structure_node_id': _structure_node_id(request.data.get('structure_node_id'))}
            for field in ('fault_type', 'system'):
                value = str(request.data.get(field, '')).strip()
                if len(value) > Dataset._meta.get_field(field).max_length:
                    raise ValueError(f'{field} 内容过长')
                shared[field] = value
            entries = []
            for index, uploaded in enumerate(files):
                if Path(uploaded.name).suffix.lower() not in SUPPORTED_SUFFIXES:
                    raise ValueError(f'{uploaded.name}：不支持的文件格式')
                entry = metadata.get(str(index))
                if not isinstance(entry, dict):
                    raise ValueError('文件目录信息无效')
                path = str(entry.get('source_path', '')).replace('\\', '/')
                relative = PurePosixPath(path)
                if relative.is_absolute() or len(relative.parts) < 2 or relative.parts[0] != folder or '..' in relative.parts:
                    raise ValueError('请选择一个同批次文件夹，文件必须位于该目录内')
                entries.append((uploaded, {**shared, 'source_path': path}))
            identity = {'batch_key': uuid4().hex, 'batch_label': name,
                        'batch_info': {'identified_by': 'selected_folder', 'batch_identity': folder}}
            policy = cleaning_options(request.data['cleaning']) if 'cleaning' in request.data else None
            dataset, _ = import_batch_files(entries, identity, cleaning=policy)
            return Response(self.item(dataset), status=201)
        except CleaningImportError as exc:
            return Response({'detail': str(exc), 'cleaning_reports': [public_source(item) for item in exc.reports]}, status=400)
        except (ValueError, OSError, UnicodeError) as exc:
            return Response({'detail': str(exc)}, status=400)

    @action(detail=False, methods=['post'], url_path='batch-import')
    def batch_import(self, request, *args, **kwargs):
        files = request.FILES.getlist('files') or request.FILES.getlist('file')
        if not files or len(files) > 2000:
            return Response({'detail': '请选择 1～2000 个数据文件'}, status=400)
        try:
            metadata = json.loads(request.data.get('metadata', '{}') or '{}')
            policy = cleaning_options(request.data['cleaning']) if 'cleaning' in request.data else None
            if not isinstance(metadata, dict) or any(not isinstance(entry, dict) for entry in metadata.values()):
                raise ValueError('metadata 必须是按文件索引组织的 JSON 对象')
        except (TypeError, ValueError) as exc:
            return Response({'detail': str(exc)}, status=400)
        groups, results, batches = {}, [], []
        for index, uploaded in enumerate(files):
            entry = metadata.get(str(index), {})
            dataset = None
            original = None
            try:
                if Path(uploaded.name).suffix.lower() not in SUPPORTED_SUFFIXES:
                    raise ValueError('不支持的文件格式')
                entry = {**entry, 'structure_node_id': _structure_node_id(entry.get('structure_node_id'))}
                identity = batch_identity(entry.get('source_path') or uploaded.name, entry.get('batch_label', ''))
                if identity:
                    group = groups.setdefault(identity['batch_key'], {'identity': identity, 'entries': []})
                    group['entries'].append((uploaded, entry))
                else:
                    normalized, cleanup, raw = prepare_upload(uploaded, policy)
                    name = normalized.name
                    with transaction.atomic():
                        dataset = Dataset.objects.create(file=normalized, name=entry.get('name') or name,
                            **{key: entry.get(key, '') for key in ('fault_type','system','component')},
                            source=entry.get('source', 'offline'), structure_node_id=entry['structure_node_id'])
                        report = inspect_file(dataset.file.path, display_name=uploaded.name)
                        if cleanup:
                            from django.core.files.base import ContentFile
                            from django.core.files.storage import default_storage
                            original = default_storage.save(f'datasets/original_uploads/{dataset.pk}/{Path(uploaded.name).name}', ContentFile(raw))
                            dataset.batch_info = {'original_upload': {'original_file': original, 'file_name': uploaded.name},
                                                  'upload_audit': {'summary': aggregate([cleanup]), 'files': [cleanup]},
                                                  'import_summary': aggregate([cleanup])}
                            dataset.save(update_fields=['batch_info'])
                    results.append({'file_name': uploaded.name, 'status': 'imported', 'dataset_id': dataset.pk, 'report': report})
            except UploadExcluded as exc:
                results.append({'file_name': uploaded.name, 'status': 'excluded', 'cleanup': exc.report})
            except Exception as exc:
                if dataset is not None:
                    from django.core.files.storage import default_storage
                    if dataset.file: default_storage.delete(dataset.file.name)
                    if original: default_storage.delete(original)
                results.append({'file_name': uploaded.name, 'status': 'failed', 'error': str(exc)})
        for group in groups.values():
            identity, entries = group['identity'], group['entries']
            try:
                dataset, reports = import_batch_files(entries, identity, cleaning=policy)
                results.extend(reports)
                batches.append({'batch_key': dataset.batch_key, 'batch_label': dataset.batch_label, 'status': 'merged',
                                'dataset_id': dataset.pk, 'source_count': dataset.batch_info['source_count'],
                                'row_count': dataset.batch_info['row_count']})
            except Exception as exc:
                results.extend({'file_name': uploaded.name, 'status': 'failed', 'error': str(exc)} for uploaded, _ in entries)
                batches.append({'batch_key': identity['batch_key'], 'batch_label': identity['batch_label'], 'status': 'failed', 'error': str(exc)})
        return Response({'ok': True, 'total': len(files), 'imported': sum(item['status'] == 'imported' for item in results),
                         'excluded': sum(item['status'] == 'excluded' for item in results),
                         'failed': sum(item['status'] == 'failed' for item in results), 'results': results, 'batches': batches}, status=201)

    @action(detail=True, methods=['post'], url_path='rebuild-batch')
    def rebuild_batch(self, request, pk=None):
        dataset = self.get_object()
        if not dataset.batch_key:
            return Response({'detail': '此数据集没有批次标记'}, status=400)
        try:
            return Response(self.item(merge_batch(dataset.batch_key)))
        except (ValueError, OSError) as exc:
            return Response({'detail': str(exc)}, status=400)

    @action(detail=True, methods=['get'], url_path='source-detail')
    def source_detail(self, request, pk=None):
        dataset = self.get_object()
        try:
            source_id = request.query_params.get('source_id')
            source = source_entry(dataset, source_id)
            report = inspect_file(input_path(dataset, source_id), display_name=source['name'])
            return Response({**public_source(source), 'columns': report['columns'], 'preview': report['sample'], 'quality': report})
        except (ValueError, OSError) as exc:
            return Response({'detail': str(exc)}, status=400)

    @action(detail=False, methods=['post'], url_path='inspect')
    def inspect(self, request, *args, **kwargs):
        """Validate files without saving them; useful before a large import."""
        files = request.FILES.getlist('files') or request.FILES.getlist('file')
        if not files: return Response({'detail': '请至少选择一个文件'}, status=400)
        import tempfile, os
        reports = []
        for uploaded in files[:2000]:
            suffix = Path(uploaded.name).suffix
            try:
                with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                    for chunk in uploaded.chunks(): tmp.write(chunk)
                    path = tmp.name
                reports.append({'status': 'ok', 'report': inspect_file(path, display_name=uploaded.name)})
            except Exception as exc:
                reports.append({'status': 'failed', 'file_name': uploaded.name, 'error': str(exc)})
            finally:
                if 'path' in locals(): os.unlink(path); del path
        return Response({'ok': True, 'reports': reports})
    def destroy(self, request, *args, **kwargs):
        d = self.get_object()
        from django.core.files.storage import default_storage
        for source in d.batch_info.get('sources', []):
            if source.get('file'): default_storage.delete(source['file'])
            if source.get('original_file'): default_storage.delete(source['original_file'])
        for source in d.batch_info.get('upload_audit', {}).get('files', []):
            if source.get('original_file'): default_storage.delete(source['original_file'])
        if d.batch_info.get('original_upload', {}).get('original_file'):
            default_storage.delete(d.batch_info['original_upload']['original_file'])
        if d.file:
            d.file.delete(save=False)
        d.delete()
        return Response(status=204)
    def partial_update(self,request,*a,**k):
        dataset=self.get_object()
        try:
            update_fields = []
            if 'name' in request.data:
                if not isinstance(request.data.get('name'), str):
                    return Response({'detail':'数据集名称必须是文本'}, status=400)
                name = request.data['name'].strip()
                if not name:
                    return Response({'detail':'数据集名称不能为空'}, status=400)
                if len(name) > 200:
                    return Response({'detail':'数据集名称最多 200 个字符'}, status=400)
                dataset.name = name
                update_fields.append('name')
            if 'structure_node_id' in request.data:
                dataset.structure_node_id=_structure_node_id(request.data.get('structure_node_id'))
                update_fields.append('structure_node')
            if not update_fields:
                return Response({'detail':'只支持更新 name 或 structure_node_id'}, status=400)
            dataset.save(update_fields=update_fields)
        except ValueError as exc:
            return Response({'detail':str(exc)},status=400)
        return Response(self.item(dataset))
    @staticmethod
    def item(x): return {'id':x.id,'name':x.name,'source':x.source,'fault_type':x.fault_type,'injection_time':x.injection_time,'launch_number':x.launch_number,'degradation':x.degradation,'system':x.system,'component':x.component,'structure_node_id':x.structure_node_id,'structure_node_key':x.structure_node.node_key if x.structure_node_id else None,'structure_node_name':x.structure_node.name if x.structure_node_id else None,'file':x.file.url if x.file else None,'batch_key':x.batch_key,'batch_label':x.batch_label,'batch_role':x.batch_role,'source_path':x.source_path,'batch_info':{key:value for key,value in x.batch_info.items() if key not in ('signals','sources','upload_audit','original_upload')},'has_original_upload':bool(x.batch_info.get('original_upload'))}


def public_source(source):
    return {**{key: value for key, value in source.items() if key not in ('file', 'sha256', 'original_file', 'original_sha256')},
            'has_original': bool(source.get('original_file'))}
