from __future__ import annotations
import json
import os
from pathlib import Path
import secrets
import sys

ROOT=Path(__file__).resolve().parent
DATA=Path(os.getenv('PDF_SERVICE_DATA',str(Path(os.getenv('LOCALAPPDATA',Path.home()))/'DeskBits/pdf_service')))
PORT=int(os.getenv('PDF_SERVICE_PORT','18876'))


def initialize():
    DATA.mkdir(parents=True,exist_ok=True)
    keyfile=DATA/'api-token.txt'
    if not keyfile.exists():
        with keyfile.open('x',encoding='utf-8') as stream:stream.write(secrets.token_urlsafe(32))
    model_config=ROOT/'data/mineru.json'
    if not model_config.exists():
        raise RuntimeError('MinerU model configuration missing; run setup first')
    return keyfile.read_text(encoding='utf-8').strip()


def deepseek_key():
    # Use only an explicitly supplied key; never reuse other applications' credentials.
    return os.getenv('DEEPSEEK_API_KEY','').strip()


def mineru_env():
    env=os.environ.copy()
    env.update(USE_TF='0',USE_FLAX='0',MINERU_MODEL_SOURCE='local',
               MINERU_TOOLS_CONFIG_JSON=str(ROOT/'data/mineru.json'),OMP_NUM_THREADS='4',
               MKL_NUM_THREADS='4',PYTHONUTF8='1',HF_HUB_OFFLINE='1',TOKENIZERS_PARALLELISM='false')
    return env


def mineru_python():
    return os.getenv('PDF_SERVICE_MINERU_PYTHON',str(ROOT/'.venv/Scripts/python.exe'))
