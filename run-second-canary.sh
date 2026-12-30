#!/bin/sh
# Execute only after explicit approval of the fixed synthetic request.
set -eu
CANARY_ROOT=/volume1/docker/paperless-ai/canary-diagnostics
chmod 444 "$CANARY_ROOT/canary.py"
docker run --rm -i --user 0:0 --network none --read-only --cap-drop ALL --cap-add CHOWN --cap-add FOWNER --cap-add DAC_OVERRIDE --security-opt no-new-privileges:true --mount type=bind,src="$CANARY_ROOT/attempt-2",dst=/canary-state --entrypoint python paperless-privacy-bridge:0.3.1 - <<'PY'
import os
from pathlib import Path
p=Path('/canary-state')
for file in p.iterdir():
    if file.is_symlink() or not file.is_file() or file.name not in ('canary.lock','canary.sqlite3','canary.sqlite3-journal','request.json'):
        raise SystemExit('unexpected_canary_state; no_send')
for file in p.iterdir():
    os.chown(file,10001,10001);os.chmod(file,0o600)
os.chown(p,10001,10001);os.chmod(p,0o700)
print('canary_permissions_ready; no_secret_output')
PY
docker run --rm --user 10001:10001 --read-only --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 32 --memory 128m --network bridge --mount type=bind,src="$CANARY_ROOT/canary.py",dst=/app/canary.py,readonly --mount type=bind,src="$CANARY_ROOT/attempt-2",dst=/canary-state --mount type=bind,src=/volume1/docker/paperless-ai/secrets/anthropic_api_key,dst=/run/secrets/anthropic_api_key,readonly --entrypoint python paperless-privacy-bridge:0.3.1 /app/canary.py send --approve-send 08d8c6c7765391895376f993ae14add7a3716bcd3735811fd8d0a65dc443a88d
