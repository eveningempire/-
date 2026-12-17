"""Import simulation folders into one-row datasets and absorb exact old copies."""
import hashlib
import json
import sqlite3
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from datasets.batches import batch_identity, import_batch_files
from datasets.batch_processing import SUPPORTED_SUFFIXES
from datasets.models import Dataset


class Command(BaseCommand):
    help = '按每个仿真文件夹导入整批数据，每批只保存一条 Dataset 记录；归并内容完全一致的旧独立记录。'

    def add_arguments(self, parser):
        parser.add_argument('directory', type=Path)
        parser.add_argument('--report', type=Path, default=Path(settings.BASE_DIR) / 'output/laboratory_import/report.json')
        parser.add_argument('--absorb-existing', action='store_true')

    def handle(self, *args, **options):
        root = options['directory'].resolve()
        report_path = options['report'].resolve()
        if not root.is_dir():
            raise CommandError('数据总文件夹不存在')
        report_path.parent.mkdir(parents=True, exist_ok=True)
        database = settings.DATABASES['default']
        backup = None
        if database['ENGINE'] == 'django.db.backends.sqlite3' and str(database['NAME']) != ':memory:':
            backup = report_path.parent / f"database-before-import-{datetime.now():%Y%m%d-%H%M%S}.sqlite3"
            with sqlite3.connect(str(database['NAME'])) as source, sqlite3.connect(backup) as target:
                source.backup(target)
        report = {'source': str(root), 'database': str(database['NAME']), 'backup': str(backup) if backup else None,
                  'count_before': Dataset.objects.count(), 'batches': [], 'absorbed_records': []}
        for folder in sorted(path for path in root.iterdir() if path.is_dir()):
            paths = sorted(path for path in folder.rglob('*') if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES)
            if not paths:
                continue
            with ExitStack() as stack:
                entries = [(File(stack.enter_context(path.open('rb')), name=path.name),
                            {'source_path': str(path.relative_to(root)).replace('\\', '/')}) for path in paths]
                identity = batch_identity(entries[0][1]['source_path'])
                try:
                    dataset, _ = import_batch_files(entries, identity)
                except Exception as exc:
                    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
                    raise CommandError(f'{folder.name} 导入失败：{exc}') from exc
            item = {'id': dataset.pk, 'name': dataset.name, 'files': dataset.batch_info['source_count'],
                    'row_count': dataset.batch_info['row_count'], 'batch_key': dataset.batch_key}
            report['batches'].append(item)
            self.stdout.write(json.dumps(item, ensure_ascii=False))
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        if not report['batches']:
            raise CommandError('未找到可导入的数据文件')
        if options['absorb_existing']:
            known = {}
            for batch in Dataset.objects.filter(pk__in=[item['id'] for item in report['batches']]):
                for source in batch.batch_info['sources']:
                    known.setdefault((Path(source['name']).stem, source['sha256']), []).append((batch, source))
            from phm.models import FaultEvent
            for old in Dataset.objects.filter(batch_role='').order_by('pk'):
                stem = Path(old.name).stem
                if not any(key[0] == stem for key in known) or not old.file or not Path(old.file.path).is_file():
                    continue
                digest = hashlib.sha256(Path(old.file.path).read_bytes()).hexdigest()
                matches = known.get((stem, digest), [])
                if len(matches) != 1:
                    continue
                batch, source = matches[0]
                # Keep a reversible manifest and every original media file.
                record = {'id': old.pk, 'name': old.name, 'file': old.file.name, 'batch_id': batch.pk,
                          'source_id': source['source_id'], 'created_at': old.created_at.isoformat(),
                          'source': old.source, 'system': old.system, 'component': old.component,
                          'fault_type': old.fault_type, 'structure_node_id': old.structure_node_id}
                report['absorbed_records'].append(record)
                report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
                with transaction.atomic():
                    for event in FaultEvent.objects.filter(diagnosis__dataset_id=old.pk):
                        event.diagnosis.update({'dataset_id': batch.pk, 'source_id': source['source_id'],
                                                'source_key': f'batch-source:{batch.pk}:{source["source_id"]}',
                                                'source_csv': source['name']})
                        event.save(update_fields=['diagnosis'])
                    old.delete()
        report['count_after'] = Dataset.objects.count()
        report['batch_count'] = len(report['batches'])
        report['file_count'] = sum(item['files'] for item in report['batches'])
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        self.stdout.write(self.style.SUCCESS(f'导入完成：{report["batch_count"]} 批 / {report["file_count"]} 文件，归并 {len(report["absorbed_records"])} 条旧记录。'))
