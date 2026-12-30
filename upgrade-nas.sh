#!/bin/sh
set -eu
if [ -f /volume1/docker/paperless-ai/gateway-deployment/active.json ]; then
  echo 'Externe KI-Anbindung aktiv. Bitte docs/ARCHITEKTUR.md verwenden; dieser alte Ablauf wird nicht ausgeführt.'
  exit 1
fi
cd /volume1/docker/paperless-ai/project-v0.5.0
docker compose -p project build
# Backup current journal and local profile before recreating the service.
docker compose -p project exec -T privacy-bridge python - <<'PY'
import datetime
import os
from pathlib import Path
import shutil
import sqlite3
os.umask(0o077)
p=Path('/state/backups')/('before-v0.5.2-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
p.mkdir(parents=True)
src=sqlite3.connect('file:/state/state.sqlite3?mode=ro',uri=True)
dst=sqlite3.connect(p/'state.sqlite3')
src.backup(dst)
dst.close();src.close()
for file in ('baseline.json','privacy.json'):
    source=Path('/state')/file
    if source.is_symlink():
        raise SystemExit('backup_symlink_blocked')
    if source.exists(): shutil.copyfile(source,p/file)
print('pre_update_backup_ok')
PY
# This generic upgrade returns to dry-run. For an already approved NAS live
# deployment, use its existing private override (see docs/ARCHITEKTUR.md).
docker compose -p project up -d --no-build
