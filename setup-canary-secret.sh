#!/bin/sh
# Run only in your own interactive NAS SSH terminal. Never share the key.
set -eu
sudo python3 - <<'PY'
import getpass
import os
from pathlib import Path
root=Path('/volume1/docker/paperless-ai/secrets')
if root.is_symlink(): raise SystemExit('Secret-Verzeichnis darf kein Symlink sein.')
root.mkdir(mode=0o700,exist_ok=True)
p=root/'anthropic_api_key'
if p.exists() or p.is_symlink():
    raise SystemExit('Secret-Datei existiert bereits; nicht überschrieben. Keine Ausgabe des Inhalts.')
a=getpass.getpass('Anthropic API-Key (unsichtbare Eingabe): ')
b=getpass.getpass('API-Key erneut eingeben: ')
if a!=b or not a.startswith('sk-ant-') or len(a)<32:
    raise SystemExit('Eingaben stimmen nicht überein oder Format ungültig. Nichts gespeichert.')
os.umask(0o077)
fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400)
with os.fdopen(fd,'w') as stream:
    stream.write(a.strip()+'\n')
    stream.flush();os.fsync(stream.fileno())
os.chown(p,10001,10001)
print('API-Key lokal gespeichert. Noch keine Verbindung zu Anthropic.')
PY
