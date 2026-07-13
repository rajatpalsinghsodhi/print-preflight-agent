import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(os.path.dirname(os.path.abspath(__file__)))

import uvicorn

host = os.environ.get("HOST", "0.0.0.0")
port = int(os.environ.get("PORT", "8000"))

uvicorn.run("backend.server:app", host=host, port=port, loop="asyncio", http="h11")
