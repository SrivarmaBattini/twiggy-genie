import os
import socket
import tempfile
import threading
import time

import httpx
import pytest
import uvicorn

tmp = tempfile.TemporaryDirectory()
os.environ["DB_PATH"] = tmp.name + "/test.db"
# The default suite always uses a disposable SQLite file, even with a cloud URL in .env.
os.environ["DATABASE_URL"] = os.getenv("TWIGGY_TEST_DATABASE_URL", "")
os.environ["GEMINI_API_KEY"] = ""
os.environ["GENIE_REPLY_MODE"] = "template"
os.environ["MCP_URL"] = ""
from backend.main import app


@pytest.fixture(scope="session")
def api():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = "http://127.0.0.1:" + str(sock.getsockname()[1])
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    with httpx.Client(base_url=url, timeout=30, trust_env=False) as client:
        yield client
    server.should_exit = True
    thread.join(5)


@pytest.fixture
def token(api):
    return api.post(
        "/api/eval/token",
        json=dict(city="Bengaluru", diet="veg", allergens=[], budget=5000),
    ).json()["token"]
