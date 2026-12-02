"""Package a built runtime as verified maximum-compression 7z and legacy ZIP."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.updates.package import (MANIFEST_NAME,extract_verified_archive,file_sha256,
                                write_package_manifest,write_release_descriptor,write_release_volumes)


def package(root,version,entry,output,seven_zip,runtime=None,volume_mib=None):
    root,output=Path(root).resolve(),Path(output).resolve()
    if output==root or root in output.parents:
        raise ValueError('Output directory must be outside the runtime directory')
    if volume_mib is not None and (type(volume_mib) is not int or not 1 <= volume_mib <= 90):
        raise ValueError('Release volume size must be 1 to 90 MiB')
    output.mkdir(parents=True,exist_ok=True)
    manifest=write_package_manifest(root,version,entry,runtime)
    files=sorted([*manifest['files'],MANIFEST_NAME])
    results=[]
    # Build in an isolated directory so an interrupted compression never becomes
    # a publishable release asset. Only complete, re-extracted packages are moved.
    with tempfile.TemporaryDirectory(prefix='release-',dir=output) as temporary:
        staging=Path(temporary)
        zip_path=staging/f'CS2Toolkit_v{version}.zip'
        with zipfile.ZipFile(zip_path,'w',zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
            for name in files:archive.write(root/name,root.name+'/'+name)
        seven_path=staging/f'CS2Toolkit_v{version}.7z'
        listing=staging/'files.txt';listing.write_text('\n'.join(files)+'\n',encoding='utf-8')
        subprocess.run([str(seven_zip),'a','-t7z',str(seven_path),'@'+str(listing),'-scsUTF-8',
            '-mx=9','-m0=LZMA2','-md=64m','-ms=on','-mmt=2','-mtc=off','-mta=off','-mtm=off',
            '-bso0','-bsp0'],cwd=root,check=True)
        for archive in (seven_path,zip_path):
            digest=file_sha256(archive)
            _,verified=extract_verified_archive(archive,staging/('verify'+archive.suffix),version,digest)
            if verified!=manifest:raise ValueError('Archive build differs from the runtime')
            target=output/archive.name
            archive.replace(target)
            descriptor=write_release_descriptor(target,manifest)
            if volume_mib is not None:
                descriptor=write_release_volumes(target,manifest,volume_mib*1024*1024)
            description=json.loads(descriptor.read_text(encoding='utf-8'))
            results.append(dict(archive=str(target),bytes=target.stat().st_size,sha256=digest,
                                descriptor=str(descriptor),checksum=str(target)+'.sha256',
                                parts=description.get('parts',[])))
    return dict(version=version,build_id=manifest['build_id'],files=len(manifest['files']),packages=results)


if __name__=='__main__':
    parser=argparse.ArgumentParser(__doc__)
    parser.add_argument('--root',required=True)
    parser.add_argument('--version',required=True)
    parser.add_argument('--entry',required=True)
    parser.add_argument('--runtime')
    parser.add_argument('--output',required=True)
    parser.add_argument('--volume-mib',type=int,help='Also create ZIP and 7z volumes (1–90 MiB each)')
    parser.add_argument('--seven-zip',default=shutil.which('7z') or r'C:\Program Files\7-Zip\7z.exe')
    args=parser.parse_args()
    print(json.dumps(package(args.root,args.version,args.entry,args.output,args.seven_zip,args.runtime,args.volume_mib),ensure_ascii=False))
