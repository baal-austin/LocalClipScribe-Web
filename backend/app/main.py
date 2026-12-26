"""Minimal local development API. No business endpoints are implemented."""
from fastapi import FastAPI
from pydantic import BaseModel


class Health(BaseModel):
    status: str
    phase: str
    ready: bool


def create_app() -> FastAPI:
    app = FastAPI(title="LocalClipScribe", version="0.1.0")

    @app.get("/health/live", response_model=Health, tags=["Operations"])
    def live() -> Health:
        return Health(status="ok", phase="foundation", ready=False)

    return app


app = create_app()
