"""Single-process local server for the dashboard and both APIs."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from tomato.common import init_db
from tomato.control import app as control_app
from tomato.gateway import app as gateway_app

app = FastAPI(title="Tomato AI Platform · Local")
app.include_router(control_app.router)
app.include_router(gateway_app.router)


@app.on_event("startup")
async def startup() -> None:
    init_db()


WEB_DIR = Path(__file__).resolve().parent.parent / "web"
app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")


def run() -> None:
    import uvicorn

    uvicorn.run("tomato.devserver:app", host="127.0.0.1", port=8080)
