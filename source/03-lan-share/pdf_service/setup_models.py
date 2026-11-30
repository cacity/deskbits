"""Configure this service's own pinned official model cache; no global config edits."""
import json
from pathlib import Path
from huggingface_hub import snapshot_download

REVISION='1d9a3cd772329d0f83d84638a789296863f940f9'
MODEL_REPO='opendatalab/PDF-Extract-Kit-1.0'
root=Path(__file__).resolve().parent
models=snapshot_download(MODEL_REPO,revision=REVISION,allow_patterns=['models/**'])
config={'models-dir':{'pipeline':models,'vlm':''}}
(root/'data').mkdir(exist_ok=True)
(root/'data/mineru.json').write_text(json.dumps(config,indent=2),encoding='utf-8')
print('Official pipeline models configured for this service.')
