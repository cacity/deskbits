import uvicorn
from .api import create_app
from .config import PORT

if __name__=='__main__':
    uvicorn.run(create_app(),host='127.0.0.1',port=PORT,log_level='warning',access_log=False)
