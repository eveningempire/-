import tempfile
from pathlib import Path

from django.test import SimpleTestCase
from django.core.files.uploadedfile import SimpleUploadedFile

from .batch_processing import inspect_file, normalize_text_upload


class BatchProcessingTests(SimpleTestCase):
    def test_csv_quality_report_is_streamed_and_classified(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'propulsion_pressure.csv'
            path.write_text('time,pressure\n0,1.0\n1,0.9\n2,\n', encoding='utf-8')
            report = inspect_file(path)
        self.assertEqual(report['row_count'], 3)
        self.assertEqual(report['numeric_columns'], ['time', 'pressure'])
        self.assertEqual(report['missing_value_count'], 1)
        self.assertEqual(report['inferred_metadata']['system'], '推进系统')
        self.assertEqual(report['quality_status'], 'warning')

    def test_numeric_fast_path_matches_general_report_across_chunk_boundaries(self):
        # Two columns plus FaultFlag make a chunk boundary at row 33333.
        rows = ['t(s),pressure,FaultFlag\n']
        for index in range(33336):
            timestamp = index if index < 33333 else index - 1
            rows.append(f'{timestamp},1.0000000000000002,{2 if index == 33334 else int(index >= 33332)}\n')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'numeric.csv'
            path.write_text(''.join(rows), encoding='utf-8-sig')
            fast = inspect_file(path)
            reference = inspect_file(path, fast_numeric=False)
        self.assertEqual(fast, reference)
        self.assertEqual(fast['time_summary']['non_increasing_count'], 1)
        self.assertEqual(fast['fault_label_summary']['first_fault_time'], 33332)

    def test_numeric_fast_path_preserves_dialect_precision_and_warning_fallback(self):
        contents = [
            'time;压力;FaultFlag\n-1.0000000000000002;1e-30;0\n0;2;1\n',
            'time\tpressure\n-1\t2\n0\t3\n',
            'time,pressure,name\n0,1,pump\n1,2,valve\n',
            'time,pressure\n0,1\n1,\n2,NaN\n3,inf\n4,bad\n',
            'time,pressure\n0,1\n' + '1,2\n' * 25 + '2,3,extra\n',
            'time,pressure\n0,1\n' + '1,2\n' * 25 + '2\n',
            'time,pressure\n0,1\n' + '1,2\n' * 25 + '   \n',
            'time,pressure\n',
            'time,pressure,pressure\n0,1,2\n1,2,3\n',
            'time,pressure\n0,1\n\n1,2\n',
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.csv'
            for content in contents:
                with self.subTest(content=content[:60]):
                    path.write_text(content, encoding='utf-8-sig')
                    self.assertEqual(inspect_file(path), inspect_file(path, fast_numeric=False))

    def test_recorder_normalization_preserves_raw_numeric_strings_and_units(self):
        raw = '  t(s)    温度(℃)\r\n  -74.673100   32.635213400000001\r\n\r\n -74.668100\t32.6352134\n'
        normalized, name = normalize_text_upload(SimpleUploadedFile('recorder.txt', raw.encode('gb18030')))
        self.assertEqual(name, 'recorder.csv')
        self.assertEqual(normalized.read().decode('utf-8-sig'),
                         't(s),温度(℃)\r\n-74.673100,32.635213400000001\r\n-74.668100,32.6352134\r\n')
