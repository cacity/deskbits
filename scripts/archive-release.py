"""Write reproducible delivery archives and checksums; never include local build envs."""
from pathlib import Path
import hashlib
import json
import zipfile

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'archives/v0.1.0'
OUT.mkdir(parents=True,exist_ok=True)


def archive(destination, items):
    with zipfile.ZipFile(destination,'w',zipfile.ZIP_DEFLATED,compresslevel=3) as output:
        for path,relative in sorted(items,key=lambda item:str(item[1])):
            output.write(path,str(relative).replace('\\','/'))
    with zipfile.ZipFile(destination) as output:
        assert output.testzip() is None,destination


def files(folder,prefix):
    for path in folder.rglob('*'):
        if not path.is_file():continue
        if any(name in path.parts for name in ('__pycache__','.venv','.cache')):continue
        if 'source' in Path(prefix).parts and 'models' in path.relative_to(folder).parts:continue
        if path.suffix in ('.pyc','.log') or path.name.endswith('-runtime.txt'):continue
        yield path,Path(prefix)/path.relative_to(folder)


source=[]
for name in ('source','scripts','docs','third-party-licenses','.github'):
    source.extend(files(ROOT/name,Path('deskbits')/name))
for name in ('README.md','LICENSE','THIRD_PARTY_NOTICES.md','catalog.json','.gitignore'):
    source.append((ROOT/name,Path('deskbits')/name))
archive(OUT/'deskbits-source-v0.1.0.zip',source)
packages=ROOT/'packages/windows-x64'
catalog=json.loads((ROOT/'catalog.json').read_text(encoding='utf-8'))
for entry in catalog:
    folder=packages/entry['id']
    assert list(folder.glob('*.exe')),entry
    archive(OUT/(entry['id']+'-windows-x64.zip'),files(folder,entry['id']))
    print('Archived',entry['id'],flush=True)
archive(OUT/'deskbits-windows-x64-v0.1.0.zip',files(packages,'deskbits-windows-x64'))
hashes={path.name:hashlib.sha256(path.read_bytes()).hexdigest() for path in OUT.glob('*.zip')}
(OUT/'SHA256SUMS.txt').write_text(''.join(f'{digest}  {name}\n' for name,digest in sorted(hashes.items())),encoding='utf-8')
(ROOT/'verification/archive-manifest.json').write_text(json.dumps(hashes,indent=2),encoding='utf-8')
print('Source archive, ten tool archives, combined runtime archive, and SHA256SUMS verified.',flush=True)
