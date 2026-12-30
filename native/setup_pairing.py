"""Run once in a network-less privileged helper with only /nas mounted."""
import os
from pathlib import Path
import secrets
root=Path('/nas/secrets')
if root.is_symlink() or not root.is_dir():raise SystemExit('invalid_secret_directory')
p=root/'native_bridge_token'
if p.is_symlink() or (p.exists() and not p.is_file()):raise SystemExit('invalid_native_pairing_file')
if not p.exists():
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400)
    with os.fdopen(fd,'w') as stream:
        stream.write(secrets.token_urlsafe(48)+'\n');stream.flush();os.fsync(stream.fileno())
if p.stat().st_size<32:raise SystemExit('invalid_native_pairing_size')
os.chown(p,10001,10001)
# Both containers may have different UIDs. File mounts are read-only and the
# containing host directory remains private (UID 10001, mode 0700).
os.chmod(p,0o444)
print('native_pairing_ready; no_secret_output')
