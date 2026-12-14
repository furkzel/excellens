"""ExcelLens 4.0.0 recipient-side preparation. No installation or upload."""
from pathlib import Path
from urllib.request import Request, HTTPRedirectHandler, build_opener
from urllib.parse import urlsplit
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_STORED, ZipInfo
import argparse, hashlib, json, shutil, sys, time

HERE = Path(__file__).resolve().parent
LOCK = 'bf18e558390c86b18084c36b30d84b7ce1e42d4536018b86c11caee4a1839bcf'
NAME = 'ExcelLens-v4.0.0-Offline-PRIVATE.zip'
NOTE = b"""Private offline transfer for the same authorized recipient only.
Do not upload, sell or forward. Retain the matching Qt and PySide sources in
sources/ alongside the wheels. See the Windows ZIP notices for license texts,
source access and library replacement. Extract beside the application and use
.\\Install.ps1 -Wheelhouse '<absolute path to extracted wheelhouse>'
"""

def require(ok, detail):
    if not ok:
        raise ValueError(detail)

def digest(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()

class Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        require(url.scheme == 'https' and not url.username and not url.password, 'HTTPS required')
        if urlsplit(req.full_url).hostname == 'files.pythonhosted.org':
            require(url.hostname == 'files.pythonhosted.org', 'Unexpected PyPI host')
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def fetch(entry, path):
    url = entry['url']
    host = 'download.qt.io' if entry['path'].startswith('sources/') else 'files.pythonhosted.org'
    require(url.startswith('https://' + host + '/'), 'Unexpected initial host')
    require(url.endswith('/' + path.name), 'Filename mismatch')
    for attempt in range(3):
        try:
            request = Request(url, headers={'User-Agent':'ExcelLens-Offline-Preparation/4.0'})
            with build_opener(Redirect()).open(request, timeout=120) as response, path.open('wb') as dst:
                require(response.status == 200, 'Unexpected response')
                remaining = entry['size']
                while block := response.read(min(1048576, remaining+1)):
                    remaining -= len(block)
                    require(remaining >= 0, 'Size overrun')
                    dst.write(block)
                if remaining:
                    raise OSError('Short download')
            break
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 + attempt)
    require(digest(path) == entry['sha256'], 'SHA-256 mismatch: '+path.name)

def build(output):
    require(digest(HERE/'upstream.json') == LOCK, 'Lock mismatch')
    lock = json.loads((HERE/'upstream.json').read_bytes())
    for filename, expected in lock['files'].items():
        require(digest(HERE/filename) == expected, 'Bad kit file: '+filename)
    output.mkdir(parents=True, exist_ok=True)
    path = output/NAME
    side = output/(NAME+'.sha256')
    require(not path.exists() and not side.exists(), 'Choose a fresh output directory')
    with TemporaryDirectory(dir=output) as tmp:
        root = Path(tmp)
        (root/'wheelhouse').mkdir()
        (root/'sources').mkdir()
        for name in lock['files']:
            shutil.copyfile(HERE/name, root/'wheelhouse'/name)
        for item in lock['downloads']:
            print('Verifying',item['path'],flush=True)
            fetch(item,root/item['path'])
        wheels = {x.name:digest(x) for x in (root/'wheelhouse').glob('*.whl')}
        spec = json.loads((HERE/'manifest.json').read_bytes())['wheels']
        require(len(wheels)==13 and wheels == {w['filename']:w['sha256'] for w in spec}, 'Wheel set mismatch')
        require(len(list((root/'sources').iterdir()))==2,'Source set mismatch')
        (root/'READ-ME.txt').write_bytes(NOTE)
        shutil.copyfile(HERE/'upstream.json',root/'sources'/'upstream.json')
        entries = sorted(p for p in root.rglob('*') if p.is_file())
        files = {p.relative_to(root).as_posix():digest(p) for p in entries}
        (root/'PRIVATE.sha256').write_bytes(''.join(f'{v}  {k}\n' for k,v in files.items()).encode())
        files['PRIVATE.sha256']=digest(root/'PRIVATE.sha256')
        archive = root/NAME
        with ZipFile(archive,'x',ZIP_STORED) as z:
            for name in files:
                info = ZipInfo(name, (2026,12,14,0,0,0))
                info.create_system=3
                info.external_attr=0o100644<<16
                with (root/name).open('rb') as src,z.open(info,'w') as dst:
                    shutil.copyfileobj(src,dst,1048576)
        with ZipFile(archive) as z:
            require(z.namelist()==list(files),'ZIP member mismatch')
            for name,expected in files.items():
                with z.open(name) as src:
                    require(hashlib.file_digest(src,'sha256').hexdigest()==expected,'Archive mismatch: '+name)
        result = digest(archive)
        with archive.open('rb') as src, path.open('xb') as dst:
            shutil.copyfileobj(src,dst,1048576)
        require(digest(path)==result,'Transfer write failed')
        with side.open('x',encoding='ascii',newline='\n') as dst:
            dst.write(result+'  '+NAME+'\n')
        print(result, NAME)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    require(sys.version_info[:2]==(3,13),'Use CPython 3.13')
    build(args.output.resolve())
