from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('datasets', '0002_dataset_structure_node')]
    operations = [
        migrations.AddField(model_name='dataset', name='batch_key', field=models.CharField(blank=True, db_index=True, max_length=64)),
        migrations.AddField(model_name='dataset', name='batch_label', field=models.CharField(blank=True, max_length=200)),
        migrations.AddField(model_name='dataset', name='batch_role', field=models.CharField(blank=True, choices=[('member', '原始测点'), ('merged', '整批合并')], max_length=12)),
        migrations.AddField(model_name='dataset', name='source_path', field=models.CharField(blank=True, max_length=1000)),
        migrations.AddField(model_name='dataset', name='batch_info', field=models.JSONField(blank=True, default=dict)),
    ]
