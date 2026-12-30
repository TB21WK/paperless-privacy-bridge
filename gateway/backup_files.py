"""Run in an isolated root helper with only explicit read-only source mounts."""
import json
import os
from pathlib import Path
import shutil
import subprocess

os.umask(0o077)
root=Path('/sources');destination=Path('/backup')
size=0
for directory,dirs,files in os.walk(root,followlinks=False):
    for name in files:
        file=Path(directory)/name
        if not file.is_symlink():size+=file.stat().st_size
if shutil.disk_usage(destination).free < size*1.2+512*1024*1024:
    raise SystemExit('backup_free_space_insufficient')
snapshot=destination/'files';snapshot.mkdir(mode=0o700)
# A same-filesystem reflink avoids needless slow, small-block reads of the NAS.
# GNU cp falls back to its regular file copy on filesystems without reflinks.
result=subprocess.run(['cp','-a','--reflink=auto','--',str(root/'paperless'),str(root/'bridge'),str(snapshot)],
                      stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
if result.returncode:raise SystemExit('backup_copy_failed')
count=0
for directory,dirs,files in os.walk(root,followlinks=False):
    for name in dirs+files:
        source=Path(directory)/name;target=snapshot/source.relative_to(root)
        old=source.lstat();new=target.lstat()
        if (old.st_mode,old.st_uid,old.st_gid)!=(new.st_mode,new.st_uid,new.st_gid):raise SystemExit('backup_metadata_mismatch')
        if source.is_symlink():
            if os.readlink(source)!=os.readlink(target):raise SystemExit('backup_link_mismatch')
        elif source.is_file():
            if old.st_size!=new.st_size:raise SystemExit('backup_size_mismatch')
            count+=1
if not count:raise SystemExit('backup_empty')
print(json.dumps({'private_file_backup_ok':True,'source_bytes':size,'verified_files':count}))
