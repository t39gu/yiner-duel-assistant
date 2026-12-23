"""FastAPI application entrypoint for 银耳斗技小助手 (127.0.0.1:8765)."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.config import BUNDLE_ROOT, PROJECT_ROOT, settings
from backend.db.database import SessionLocal, init_db
from backend.db.seed import seed_initial_data
from backend.services.model_arena import warmup_recommendation_caches
from backend.routers import (
    draft_notes,
    hot_lineups,
    matches,
    models,
    recognition,
    recommend,
    settings as settings_router,
    shikigami,
    sync,
    updates,
    videos,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    import threading

    init_db()
    with SessionLocal() as db:
        seed_initial_data(db)

    def _bg_warmup() -> None:
        try:
            from backend.services.recognition import recognition_engine

            recognition_engine.matcher.reload_templates()
        except Exception:
            pass
        try:
            with SessionLocal() as wdb:
                warmup_recommendation_caches(wdb)
        except Exception:
            pass

    threading.Thread(target=_bg_warmup, daemon=True).start()
    yield


app = FastAPI(
    title="银耳斗技小助手",
    version="0.4.0",
    description="本地读屏识别 + MuMu 网易大神 ADB 数据同步 + 按数据量模型赛马 + Ollama 复盘解释",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8765",
        "http://localhost:8765",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register routers
app.include_router(recognition.router)
app.include_router(recommend.router)
app.include_router(draft_notes.router)
app.include_router(hot_lineups.router)
app.include_router(sync.router)
app.include_router(updates.router)
app.include_router(matches.router)
app.include_router(models.router)
app.include_router(shikigami.router)
app.include_router(videos.router)
app.include_router(settings_router.router)


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "app": "yiner-duel-assistant",
        "version": "0.4.0",
        "bind": f"{settings.host}:{settings.port}",
        "client_mode": bool(settings.client_mode),
    }


# Serve built React SPA if frontend/dist exists (supports both source checkout and PyInstaller bundle)
FRONTEND_DIST = (
    (BUNDLE_ROOT / "frontend" / "dist")
    if (BUNDLE_ROOT / "frontend" / "dist" / "index.html").exists()
    else (PROJECT_ROOT / "frontend" / "dist")
)
if (FRONTEND_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="assets")


@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith("api/") or full_path.startswith("ws/"):
        return {"detail": "Not Found"}
    index_file = FRONTEND_DIST / "index.html"
    if index_file.exists():
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.exists() and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(index_file))
    return {
        "message": "银耳斗技小助手后端运行中（请先构建 frontend 或访问开发端口 5173）。",
        "docs": "/docs",
    }


def run():
    import uvicorn

    uvicorn.run(
        "backend.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )


if __name__ == "__main__":
    run()
