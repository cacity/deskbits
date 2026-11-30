"""Read the local gateway catalog without reading upstream account credentials."""
import os
from urllib.parse import urlsplit
import httpx


def gateway_url():
    value=os.getenv('PDF_MAGPIE_BASE_URL','http://127.0.0.1:3425/v1').rstrip('/')
    parsed=urlsplit(value)
    if parsed.scheme!='http' or parsed.hostname not in ('127.0.0.1','localhost','::1') or parsed.username or parsed.password:
        raise ValueError('Magpie must use a local loopback HTTP endpoint')
    return value


def gateway_key():return os.getenv('PDF_MAGPIE_API_KEY','magpie')


def catalog():
    try:
        with httpx.Client(trust_env=False,timeout=3) as client:
            response=client.get(gateway_url()+'/models',headers={'Authorization':'Bearer '+gateway_key()})
            response.raise_for_status();data=response.json()
        models=[item['id'] for item in data.get('data',[]) if isinstance(item,dict) and
            isinstance(item.get('id'),str) and item['id'].startswith('workbuddy-ai/')]
        return {'available':True,'models':models,'deepseek_models':[name for name in models if 'deepseek' in name.lower()]}
    except (httpx.HTTPError,ValueError,TypeError):
        return {'available':False,'models':[],'deepseek_models':[]}
