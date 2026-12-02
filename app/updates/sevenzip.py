"""Bounded 7z inspection and extraction through the bundled pinned decoder."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from .package import (UpdateError,MAX_FILES,MAX_FILE_BYTES,MAX_TOTAL_BYTES,MAX_MANIFEST_BYTES,
                      MANIFEST_NAME,_PathRegistry,safe_relative,_managed_path,_no_links,
                      _parse_manifest,version_key,file_sha256,load_manifest)

DECODER_SHA256='e80db2dad715a6c5adabe292d31ed54e11f4e9b99ca349827b50573b175891bc'

def _decoder():
    path=_no_links(Path(__file__).resolve().parents[1]/'resource_tools/7zr.exe')
    if file_sha256(path)!=DECODER_SHA256:raise UpdateError('7z decoder integrity check failed')
    return path

def _run(arguments,limit=4*1024*1024):
    from app.logic.gamebar_install import start_external_process
    with tempfile.TemporaryFile() as output:
        process=start_external_process([str(_decoder()),*arguments],stdin=subprocess.DEVNULL,
            stdout=output,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        deadline=time.monotonic()+180
        try:
            while process.poll() is None:
                if time.monotonic()>deadline or os.fstat(output.fileno()).st_size>limit:
                    raise UpdateError('7z operation exceeded its time or output budget')
                time.sleep(.04)
            if process.returncode:raise UpdateError('7z operation failed (exit %s)'%process.returncode)
            if os.fstat(output.fileno()).st_size>limit:raise UpdateError('7z output exceeded its limit')
            output.seek(0);return output.read(limit+1)
        finally:
            if process.poll() is None:process.kill();process.wait()

def parse_listing(text):
    entries={};registry=_PathRegistry();total=0
    blocks=re.split(r'\r?\n\s*\r?\n',text.strip())
    if not text.strip() or len(blocks)>MAX_FILES*2+1:raise UpdateError('Invalid 7z entry count')
    for block in blocks:
        fields={}
        for line in block.splitlines():
            if ' = ' not in line:raise UpdateError('Ambiguous 7z listing')
            key,value=line.split(' = ',1)
            if key in fields:raise UpdateError('Duplicate 7z listing field')
            fields[key]=value
        name=safe_relative(fields.get('Path','').replace('\\','/'))
        attributes=fields.get('Attributes','')
        if (fields.get('Encrypted')=='+' or any('link' in k.lower() or 'stream' in k.lower() for k in fields)
                or 'L' in attributes.split(' ')[0] or re.search(r'(?:^|\s)l[rwx-]',attributes)):
            raise UpdateError('7z links, streams and encrypted entries are unsupported')
        directory=fields.get('Folder')=='+' or attributes.startswith('D')
        if name.casefold() in entries:raise UpdateError('Duplicate 7z path')
        registry.add(name,directory)
        try:size=int(fields.get('Size',''))
        except ValueError:raise UpdateError('Invalid 7z member size')
        if size<0 or size>MAX_FILE_BYTES or (directory and size):raise UpdateError('Invalid 7z size')
        if not directory:total+=size
        if total>MAX_TOTAL_BYTES:raise UpdateError('7z extraction exceeds its size budget')
        entries[name.casefold()]=(name,size,directory)
    return list(entries.values())

def extract_sevenzip(archive,destination,expected_key):
    archive=_no_links(archive)
    try:
        listing=_run(['l','-slt','-ba','-sccUTF-8','--',str(archive)]).decode('utf-8-sig')
    except UnicodeError as error:
        raise UpdateError('Invalid UTF-8 in 7z listing') from error
    entries=parse_listing(listing)
    files={name:size for name,size,directory in entries if not directory}
    manifests=[name for name in files if name.split('/')[-1].casefold()==MANIFEST_NAME]
    if len(files)>MAX_FILES+1 or len(manifests)!=1:raise UpdateError('7z must have exactly one manifest')
    manifest_name=manifests[0];parts=manifest_name.split('/')
    if len(parts)>2 or parts[-1]!=MANIFEST_NAME or files[manifest_name]>MAX_MANIFEST_BYTES:
        raise UpdateError('Invalid 7z manifest location or size')
    prefix=parts[0]+'/' if len(parts)==2 else ''
    if prefix and any(name!=prefix[:-1] and not name.startswith(prefix) for name,_,_ in entries):
        raise UpdateError('7z package must have a single root')
    manifest=_parse_manifest(_run(['x','-so','-y','-bd','-spd','--',str(archive),manifest_name],MAX_MANIFEST_BYTES))
    if version_key(manifest['version'])!=expected_key:raise UpdateError('7z version does not match release')
    managed={name[len(prefix):]:size for name,size in files.items() if name!=manifest_name}
    if set(managed)!=set(manifest['files']):raise UpdateError('7z contents differ from manifest')
    directories=set()
    for name in manifest['files']:
        components=name.split('/')
        directories.update('/'.join(components[:n]) for n in range(1,len(components)))
    for name,_,directory in entries:
        if directory and name!=prefix[:-1]:
            relative=name[len(prefix):];_managed_path(relative)
            if relative not in directories:raise UpdateError('Unlisted 7z directory')
    destination=_no_links(destination);created=False
    try:
        if destination.exists():
            if not destination.is_dir() or any(destination.iterdir()):raise UpdateError('Extraction destination must be empty')
        else:
            if not destination.parent.is_dir():raise UpdateError('Extraction parent must exist')
            destination.mkdir()
        created=True
        _run(['x','-y','-bd','-bso0','-bsp0','-o'+str(destination),'--',str(archive)])
        root=destination/prefix[:-1] if prefix else destination
        actual=set()
        for path in root.rglob('*'):
            _no_links(path)
            if path.is_file():
                relative=path.relative_to(root).as_posix();actual.add(relative)
                if path.stat().st_nlink!=1:raise UpdateError('Hard-linked update file')
                if relative!=MANIFEST_NAME and path.stat().st_size!=managed.get(relative):
                    raise UpdateError('7z extracted size mismatch')
        if actual!=set(manifest['files'])|{MANIFEST_NAME}:raise UpdateError('7z extracted file list mismatch')
        verified=load_manifest(root)
        if verified!=manifest:raise UpdateError('7z manifest changed during extraction')
        return root,verified
    except Exception as error:
        if created:
            for path in destination.iterdir():
                if path.is_dir() and not path.is_symlink():shutil.rmtree(path)
                else:path.unlink()
        if isinstance(error,UpdateError):raise
        raise UpdateError('Cannot verify or extract 7z update') from error
