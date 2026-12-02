"""Build a reproducible, maximum-compression 7z resource pack and hash manifest."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import uuid


def sha(path):
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):digest.update(block)
    return digest.hexdigest()


def build(source, output, seven_zip, decoder):
    source,output,decoder=Path(source).resolve(),Path(output).resolve(),Path(decoder).resolve()
    files={}
    for path in sorted(source.rglob('*')):
        if path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&0x400:
            raise ValueError('Resource sources must not contain links')
        if path.is_file():
            name=path.relative_to(source).as_posix()
            if any(ord(c)<32 for c in name):raise ValueError('Invalid resource filename')
            files[name]=dict(size=path.stat().st_size,sha256=sha(path))
    if not files or 'catalog.json' not in files:raise ValueError('Missing resource catalog')
    output.mkdir(parents=True,exist_ok=True)
    temporary=output/('pack-'+uuid.uuid4().hex+'.7z')
    listing=temporary.with_suffix('.txt')
    try:
        listing.write_text('\n'.join(files)+'\n',encoding='utf-8')
        subprocess.run([str(seven_zip),'a','-t7z',str(temporary),'@'+str(listing),'-scsUTF-8',
            '-mx=9','-m0=LZMA2','-ms=on','-mmt=2','-mtc=off','-mta=off','-mtm=off'],cwd=source,check=True)
        os.replace(temporary,output/'builtin_media.7z')
        manifest=dict(schema=1,archive_sha256=sha(output/'builtin_media.7z'),decoder_sha256=sha(decoder),files=files)
        (output/'builtin_media.manifest.json').write_text(json.dumps(manifest,sort_keys=True,indent=2)+'\n',encoding='utf-8')
        return dict(files=len(files),raw_bytes=sum(info['size'] for info in files.values()),
                    compressed_bytes=(output/'builtin_media.7z').stat().st_size,sha256=manifest['archive_sha256'])
    finally:
        listing.unlink(missing_ok=True);temporary.unlink(missing_ok=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(__doc__)
    parser.add_argument('--source',default='app/builtin_media')
    parser.add_argument('--output',required=True)
    parser.add_argument('--seven-zip',default=shutil.which('7z') or r'C:\Program Files\7-Zip\7z.exe')
    parser.add_argument('--decoder',default='app/resource_tools/7zr.exe')
    args=parser.parse_args()
    print(json.dumps(build(args.source,args.output,args.seven_zip,args.decoder)))
