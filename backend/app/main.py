import asyncio
import os
import posixpath
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import socketio

from app.core.config import settings
from app.database.mongodb import connect_to_mongo, close_mongo_connection, db_instance
from app.sockets.socket_manager import sio
from app.api.auth import router as auth_router
from app.api.users import router as users_router
from app.api.contacts import router as contacts_router
from app.api.conversations import router as conversations_router
from app.api.messages import router as messages_router
from app.api.groups import router as groups_router
from app.api.meetings import router as meetings_router
from app.api.notifications import router as notifications_router
from app.api.billing import router as billing_router
from app.api.developer import router as developer_router
from app.api.polls import router as polls_router
from app.api.tenants import router as tenants_router
from app.api.uploads import router as uploads_router
from app.api.v1 import router as v1_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("lax360")

async def _webhook_worker_loop(interval_seconds: int = 5) -> None:
    """Best-effort background worker that drains durable due webhook jobs."""
    from app.core.webhook_dispatcher import process_due_webhook_jobs
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            if db_instance.is_connected and db_instance.db is not None:
                await process_due_webhook_jobs(db_instance.db, limit=20)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("Webhook worker iteration error: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Connect to MongoDB Atlas
    logger.info("Initializing Lax360 Meetings server and database connection...")
    await connect_to_mongo()
    worker_task = asyncio.create_task(_webhook_worker_loop())
    yield
    # Shutdown
    worker_task.cancel()
    try:
        await worker_task
    except asyncio.CancelledError:
        pass
    logger.info("Shutting down Lax360 Meetings API server...")
    await close_mongo_connection()

fastapi_app = FastAPI(
    title=settings.PROJECT_NAME,
    description="Lax360 Meetings - Connect Beyond Conversations. Real-Time Messaging & Meetings Platform API.",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan
)

# Robust Production CORS Configuration
# Note: Wildcard "*" is strictly avoided with allow_credentials=True for security.
cors_origins = [
    "https://chatbox-confab.vercel.app",
    "http://localhost:5173",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:3000",
]
for origin in settings.CORS_ORIGINS:
    if origin and origin != "*" and origin not in cors_origins:
        cors_origins.append(origin)

fastapi_app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_origin_regex=r"^https:\/\/chatbox-confab.*\.vercel\.app$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"],
    allow_headers=["*"],
    expose_headers=["*"],
)

# Static Uploads directory with stored-XSS hardening headers
_DANGEROUS_STATIC_EXTS = {
    ".html", ".htm", ".xhtml", ".svg", ".svgz", ".xml", ".js", ".mjs", ".cjs", ".css", ".php",
}

class HardenedUploadsStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        normalized_path = posixpath.normpath((path or "").replace("\\", "/")).lstrip("/").lower()
        _, ext = os.path.splitext(normalized_path)
        if normalized_path.startswith("documents/") or ext in _DANGEROUS_STATIC_EXTS:
            response.headers["Content-Disposition"] = "attachment"
            if ext in _DANGEROUS_STATIC_EXTS:
                response.headers["Content-Type"] = "application/octet-stream"
        return response

os.makedirs(settings.UPLOAD_DIR, exist_ok=True)

# Authenticated, tenant-scoped handler replaces the unauthenticated raw /uploads static mount
# so legacy /uploads/{category}/{filename} URLs can never bypass tenant isolation.
from fastapi import Depends as _Depends
from app.core.security import get_current_user_id as _get_current_user_id
from app.api.uploads import download_tenant_upload as _download_tenant_upload

@fastapi_app.get("/uploads/{category}/{filename}")
async def serve_tenant_upload_compat(
    category: str,
    filename: str,
    current_user_id: str = _Depends(_get_current_user_id),
):
    return await _download_tenant_upload(category, filename, current_user_id=current_user_id)

# Include API Routers under /api
fastapi_app.include_router(auth_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(users_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(contacts_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(conversations_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(messages_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(groups_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(meetings_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(notifications_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(billing_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(developer_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(polls_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(tenants_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(uploads_router, prefix=settings.API_V1_STR)
fastapi_app.include_router(v1_router, prefix=settings.API_V1_STR)

@fastapi_app.get("/api/health")
async def health_check():
    db_status = "connected" if db_instance.is_connected else "disconnected"
    if db_instance.client:
        try:
            await db_instance.client.admin.command('ping')
            db_status = "connected"
        except Exception as e:
            logger.warning("Health check database ping failed: %s", e)
            db_status = "unhealthy"
    
    return {
        "status": "ok" if db_status == "connected" else "degraded",
        "service": "Lax360 Meetings Backend API",
        "database": db_status
    }

# Root endpoint or static frontend dist if available
frontend_dist = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "dist"))
if os.path.exists(frontend_dist) and os.path.isdir(frontend_dist):
    fastapi_app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="frontend")
else:
    @fastapi_app.get("/")
    async def root():
        return {
            "app": "LAX360 MEETINGS",
            "tagline": "Connect Beyond Conversations",
            "version": "1.0.0",
            "status": "online",
            "docs": "/docs"
        }

# Wrap FastAPI with Socket.IO ASGIApp so /socket.io works whether the server is
# started with `uvicorn app.main:app` OR `uvicorn app.main:combined_asgi_app`.
combined_asgi_app = socketio.ASGIApp(
    socketio_server=sio,
    other_asgi_app=fastapi_app,
    socketio_path="socket.io"
)
app = combined_asgi_app
