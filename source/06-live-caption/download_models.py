"""Download public model payloads only; no user preferences are imported."""
from pathlib import Path
from huggingface_hub import snapshot_download

root=Path(__file__).resolve().parent/'models'
snapshot_download('Systran/faster-whisper-small.en',local_dir=root/'whisper',
                  allow_patterns=['config.json','model.bin','tokenizer.json','vocabulary.txt','README.md','LICENSE*'])
snapshot_download('gaudi/opus-mt-en-zh-ctranslate2',local_dir=root/'translate',
                  allow_patterns=['config.json','model.bin','source.spm','target.spm','shared_vocabulary.json','README.md','LICENSE*'])
print('Downloaded public Whisper and OPUS-MT models.')
