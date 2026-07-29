"""FastAPI 入口。ASR 与 S2–S6 评估管线均接真实实现。
启动：uvicorn server.main:app --reload
"""
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .db import init_db
from .pipeline.asr_client import (
    describe_asr_config,
    shutdown_local_asr,
    startup_local_asr,
)
from .pipeline.llm_client import validate_llm_config
from .config.settings import load_asr_config, load_llm_config
from .routers import sessions, reports, topics, history

app = FastAPI(
    title="试讲镜 · ShiJiang Coach API",
    description="教资面试模拟试讲的证据化评估与复盘服务。",
    version="0.2.0",
)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173"],
                   allow_methods=["*"], allow_headers=["*"])

app.include_router(topics.router, prefix="/api")
app.include_router(sessions.router, prefix="/api")
app.include_router(reports.router, prefix="/api")
app.include_router(history.router, prefix="/api")

@app.on_event("startup")
def _startup() -> None:
    startup_local_asr()
    init_db()

@app.on_event("shutdown")
def _shutdown() -> None:
    shutdown_local_asr()

@app.get("/api/health")
def health():
    components = {}
    try:
        llm = load_llm_config()
        validate_llm_config(llm)
        providers = llm.get("providers")
        components["llm"] = {
            "status": "configured",
            "providers": list(providers) if isinstance(providers, dict) else [
                str(llm.get("provider") or "legacy")
            ],
        }
    except Exception:
        # Health responses must never echo configuration values or secrets.
        components["llm"] = {"status": "invalid", "providers": []}
    try:
        components["asr"] = describe_asr_config(load_asr_config())
    except Exception:
        components["asr"] = {"status": "invalid", "backends": []}
    return {
        "ok": all(item["status"] == "configured" for item in components.values()),
        "components": components,
    }
