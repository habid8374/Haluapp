#!/bin/sh
set -e

if [ -n "$RESTORE_BACKUP_KEY" ]; then
    NEEDS_RESTORE=$(python manage.py shell -c "
from django.db import connection
from django.db.utils import ProgrammingError
try:
    with connection.cursor() as c:
        c.execute('SELECT COUNT(*) FROM finanzas_institucioneducativa')
        print(c.fetchone()[0])
except ProgrammingError:
    print(0)
" 2>/dev/null | tail -1)

    if [ "$NEEDS_RESTORE" = "0" ]; then
        echo "Restaurando backup desde R2: $RESTORE_BACKUP_KEY ..."
        python - <<'PYEOF'
import os
import boto3
from botocore.config import Config

s3 = boto3.client(
    's3',
    aws_access_key_id=os.environ['AWS_ACCESS_KEY_ID'],
    aws_secret_access_key=os.environ['AWS_SECRET_ACCESS_KEY'],
    endpoint_url=os.environ['AWS_S3_ENDPOINT_URL'],
    config=Config(signature_version='s3v4'),
    region_name='auto',
)
s3.download_file(os.environ['AWS_STORAGE_BUCKET_NAME'], os.environ['RESTORE_BACKUP_KEY'], '/tmp/restore.sql.gz')
PYEOF
        gunzip -f /tmp/restore.sql.gz
        psql "postgresql://${DB_USER}:${DB_PASSWORD}@${DB_HOST}:${DB_PORT}/${DB_NAME}" -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
        psql "postgresql://${DB_USER}:${DB_PASSWORD}@${DB_HOST}:${DB_PORT}/${DB_NAME}" -f /tmp/restore.sql
        rm -f /tmp/restore.sql
        echo "Restauración completa."
    else
        echo "Ya hay $NEEDS_RESTORE institucion(es) en la base — se omite la restauración."
    fi
fi

python manage.py migrate --no-input
python manage.py collectstatic --no-input
if [ -n "$DJANGO_SUPERUSER_USERNAME" ]; then python manage.py createsuperuser --noinput || true; fi
exec daphne -b 0.0.0.0 -p ${PORT} proyecto_colegio.asgi:application
