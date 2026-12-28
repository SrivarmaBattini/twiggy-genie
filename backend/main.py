import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import auth, oauth, password_reset, server
from .catalog import dishes, places
from .chat import router
from .database import setup


@asynccontextmanager
async def lifespan(app):
    if os.getenv("VERCEL") == "1":
        for name in ("DATABASE_URL", "JWT_SECRET"):
            if not os.getenv(name):
                raise RuntimeError(f"{name} must be configured for the hosted backend")
    setup()
    async with server.mcp.session_manager.run():
        yield


app = FastAPI(lifespan=lifespan)
app.add_middleware(server.Authenticate)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv(
        "FRONTEND_ORIGIN", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(","),
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Mcp-Session-Id",
        "MCP-Protocol-Version",
    ],
)
app.include_router(auth.router)
app.include_router(password_reset.router)


@app.exception_handler(ValueError)
async def invalid(request, exc):
    return JSONResponse({"detail": str(exc)}, 400)


@app.get("/health")
def health():
    return dict(
        restaurants=len(places),
        dishes=len(dishes),
        ai=bool(os.getenv("GEMINI_API_KEY")),
    )


server.bind(app)
oauth.bind(app)
app.include_router(router)
