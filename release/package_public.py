"""Create only the three public ZIPs. Supply the existing approved project wheel."""
from pathlib import Path
import argparse,hashlib,json,zipfile
root=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser()
parser.add_argument('--native-wheel',type=Path,required=True)
parser.add_argument('--output',type=Path,required=True)
a=parser.parse_args()
spec=json.loads((root/'release/public-inputs.json').read_bytes())
def digest(b):return hashlib.sha256(b).hexdigest()
def listing(data):
 return ''.join(digest(b)+'  '+n+'\n' for n,b in sorted(data.items())).encode()
def write(filename,data):
 data['MANIFEST.sha256']=listing(data)
 path=a.output/filename
 with zipfile.ZipFile(path,'x') as z:
  for name,b in sorted(data.items()):
   info=zipfile.ZipInfo(name,(2026,12,14,0,0,0));info.create_system=3;info.external_attr=0o100644<<16
   z.writestr(info,b,compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
 with zipfile.ZipFile(path) as z:
  if z.testzip() or sorted(z.namelist())!=sorted(data) or any(z.read(n)!=b for n,b in data.items()):raise ValueError(filename)
 (a.output/(filename+'.sha256')).write_bytes(listing({filename:path.read_bytes()}))
wheel=a.native_wheel.read_bytes()
if digest(wheel)!='09093b1e344a87836e344de503e98a5d2f3a779973ee780bfe6c337c1e70cec8':raise ValueError('Wrong project wheel')
files={}
for name,expected in spec['inputs'].items():
 p=(root/name).resolve(strict=True)
 if not p.is_relative_to(root) or p.suffix.lower() in {'.dll','.pyd','.whl','.zip','.exe'}:raise ValueError(name)
 b=p.read_bytes()
 if digest(b)!=expected:raise ValueError(name)
 files[name]=b
app={n:files[n] for n in spec['windows']}
kit={n:files[k] for n,k in spec['kit'].items()}
kit['excellens_native-4.0.0.dev4-cp313-cp313-win_amd64.whl']=wheel
source={n:files[o] for o,n in spec['source'].items()}
source['SOURCE-MAP.json.txt']=(json.dumps(spec['source'],indent=2,sort_keys=True)+'\n').encode()
for k,b in source.items():
 if not k.endswith('.txt') or '\0' in b.decode('utf8'):raise ValueError(k)
a.output.mkdir(parents=True,exist_ok=False)
for suffix,data in [('Windows',app),('Source-TXT',source),('Preparation-Kit',kit)]:
 write('ExcelLens-v4.0.0-'+suffix+'.zip',data)
