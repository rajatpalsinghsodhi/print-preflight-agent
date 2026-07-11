import sys, os
sys.path.insert(0, '/tmp/pdeps')
os.chdir(os.path.dirname(os.path.abspath(__file__)))
import uvicorn
uvicorn.run('api.server:app', host='127.0.0.1', port=8000, loop='asyncio', http='h11')
