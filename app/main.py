import os
import socket
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

INIT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS notes (
    id SERIAL PRIMARY KEY,
    title VARCHAR(150) NOT NULL,
    content TEXT NOT NULL,
    pod_name VARCHAR(128) NOT NULL DEFAULT 'unknown',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

_pool: Optional[ConnectionPool] = None
_pool_dsn: Optional[str] = None


class NoteCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=150)
    content: str = Field(..., min_length=1)


class NoteUpdate(BaseModel):
    title: str = Field(..., min_length=1, max_length=150)
    content: str = Field(..., min_length=1)


def get_db_config() -> dict:
    return {
        "host": os.getenv("DB_HOST", "").strip(),
        "port": int(os.getenv("DB_PORT", "5432").strip() or "5432"),
        "dbname": os.getenv("DB_NAME", "appdb").strip(),
        "user": os.getenv("DB_USER", "").strip(),
        "password": os.getenv("DB_PASSWORD", ""),
        "sslmode": os.getenv("DB_SSLMODE", "prefer").strip() or "prefer",
        "min_size": int(os.getenv("DB_POOL_MIN", "1").strip() or "1"),
        "max_size": int(os.getenv("DB_POOL_MAX", "5").strip() or "5"),
        "readyz_check_db": os.getenv("READYZ_CHECK_DB", "true").strip().lower() == "true",
    }


def get_pod_name() -> str:
    return os.getenv("POD_NAME", "").strip() or socket.gethostname()


def build_conninfo(cfg: dict) -> str:
    return psycopg.conninfo.make_conninfo(
        host=cfg["host"],
        port=cfg["port"],
        dbname=cfg["dbname"],
        user=cfg["user"],
        password=cfg["password"],
        sslmode=cfg["sslmode"],
        connect_timeout=5,
    )


def require_db_config(cfg: dict) -> None:
    missing = [key for key in ("host", "dbname", "user", "password") if not cfg[key]]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Missing database configuration ({', '.join(missing).upper()}). "
                "Update k8s/configmap.yaml and k8s/secret.yaml."
            ),
        )


def close_pool() -> None:
    global _pool, _pool_dsn
    if _pool is not None:
        _pool.close()
        _pool = None
        _pool_dsn = None


def get_pool(cfg: dict) -> ConnectionPool:
    global _pool, _pool_dsn
    dsn = build_conninfo(cfg)
    if _pool is None or _pool_dsn != dsn:
        close_pool()
        _pool = ConnectionPool(
            conninfo=dsn,
            min_size=cfg["min_size"],
            max_size=cfg["max_size"],
            open=True,
            kwargs={"row_factory": dict_row},
        )
        _pool_dsn = dsn
    return _pool


@contextmanager
def db_cursor():
    cfg = get_db_config()
    require_db_config(cfg)
    try:
        pool = get_pool(cfg)
        with pool.connection() as conn:
            with conn.cursor() as cur:
                yield conn, cur
    except HTTPException:
        raise
    except psycopg.OperationalError as exc:
        raise HTTPException(status_code=503, detail=f"PostgreSQL connection failed: {exc}") from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=500, detail=f"PostgreSQL error: {exc}") from exc


def ensure_schema(conn, cur) -> None:
    cur.execute(INIT_TABLE_SQL)
    conn.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    cfg = get_db_config()
    if cfg["host"] and cfg["dbname"] and cfg["user"] and cfg["password"]:
        try:
            with db_cursor() as (conn, cur):
                ensure_schema(conn, cur)
        except Exception:
            # Allow pod startup even if Postgres is still initializing; /readyz handles readiness.
            pass
    yield
    close_pool()


app = FastAPI(title="K8s PostgreSQL Notes App", version="1.0.0", lifespan=lifespan)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
def healthz():
    return {"status": "ok", "pod": get_pod_name()}


@app.get("/readyz")
def readyz():
    cfg = get_db_config()
    if not cfg["readyz_check_db"]:
        return {"status": "ready", "db_check": "skipped", "pod": get_pod_name()}
    try:
        with db_cursor() as (_, cur):
            cur.execute("SELECT 1 AS ok")
            cur.fetchone()
        return {"status": "ready", "db_check": "ok", "pod": get_pod_name()}
    except HTTPException as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "detail": exc.detail, "pod": get_pod_name()},
        )


@app.get("/api/db/status")
def db_status():
    cfg = get_db_config()
    pod = get_pod_name()
    missing = [k for k in ("host", "dbname", "user", "password") if not cfg[k]]
    if missing:
        return JSONResponse(
            status_code=200,
            content={
                "connected": False,
                "host": cfg["host"],
                "port": cfg["port"],
                "database": cfg["dbname"],
                "user": cfg["user"],
                "sslmode": cfg["sslmode"],
                "pod_name": pod,
                "message": f"Missing DB config: {', '.join(missing)}. Set ConfigMap/Secret.",
            },
        )
    try:
        with db_cursor() as (_, cur):
            cur.execute(
                """
                SELECT
                    version() AS server_version,
                    current_database() AS current_db,
                    current_user AS current_user,
                    pg_database_size(current_database()) AS db_size_bytes,
                    (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()) AS active_connections,
                    to_regclass('public.notes') IS NOT NULL AS table_ready
                """
            )
            info = cur.fetchone()
            note_count = 0
            if info["table_ready"]:
                cur.execute("SELECT count(*) AS total FROM notes")
                note_count = cur.fetchone()["total"]
            return {
                "connected": True,
                "host": cfg["host"],
                "port": cfg["port"],
                "database": info["current_db"],
                "user": info["current_user"],
                "sslmode": cfg["sslmode"],
                "server_version": info["server_version"],
                "db_size_bytes": info["db_size_bytes"],
                "active_connections": info["active_connections"],
                "table_ready": info["table_ready"],
                "note_count": note_count,
                "pod_name": pod,
                "message": "Connected to PostgreSQL successfully.",
            }
    except HTTPException as exc:
        return JSONResponse(
            status_code=200,
            content={
                "connected": False,
                "host": cfg["host"],
                "port": cfg["port"],
                "database": cfg["dbname"],
                "user": cfg["user"],
                "sslmode": cfg["sslmode"],
                "pod_name": pod,
                "message": exc.detail,
            },
        )


@app.post("/api/db/init")
def init_schema():
    with db_cursor() as (conn, cur):
        ensure_schema(conn, cur)
    return {"status": "initialized", "table": "notes", "pod_name": get_pod_name()}


@app.get("/api/notes")
def list_notes(
    search: Optional[str] = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
):
    with db_cursor() as (conn, cur):
        ensure_schema(conn, cur)
        if search and search.strip():
            term = f"%{search.strip()}%"
            cur.execute(
                """
                SELECT id, title, content, pod_name, created_at, updated_at
                FROM notes
                WHERE title ILIKE %s OR content ILIKE %s
                ORDER BY created_at DESC, id DESC
                LIMIT %s
                """,
                (term, term, limit),
            )
        else:
            cur.execute(
                """
                SELECT id, title, content, pod_name, created_at, updated_at
                FROM notes
                ORDER BY created_at DESC, id DESC
                LIMIT %s
                """,
                (limit,),
            )
        rows = cur.fetchall()
        notes = [
            {
                "id": row["id"],
                "title": row["title"],
                "content": row["content"],
                "pod_name": row["pod_name"],
                "created_at": row["created_at"].isoformat(),
                "updated_at": row["updated_at"].isoformat(),
            }
            for row in rows
        ]
        return {"count": len(notes), "served_by_pod": get_pod_name(), "notes": notes}


@app.post("/api/notes", status_code=201)
def create_note(payload: NoteCreate):
    pod = get_pod_name()
    with db_cursor() as (conn, cur):
        ensure_schema(conn, cur)
        cur.execute(
            """
            INSERT INTO notes (title, content, pod_name)
            VALUES (%s, %s, %s)
            RETURNING id, title, content, pod_name, created_at, updated_at
            """,
            (payload.title.strip(), payload.content.strip(), pod),
        )
        row = cur.fetchone()
        conn.commit()
        return {
            "id": row["id"],
            "title": row["title"],
            "content": row["content"],
            "pod_name": row["pod_name"],
            "created_at": row["created_at"].isoformat(),
            "updated_at": row["updated_at"].isoformat(),
            "status": "created",
        }


@app.put("/api/notes/{note_id}")
def update_note(note_id: int, payload: NoteUpdate):
    pod = get_pod_name()
    with db_cursor() as (conn, cur):
        ensure_schema(conn, cur)
        cur.execute(
            """
            UPDATE notes
            SET title = %s, content = %s, pod_name = %s, updated_at = NOW()
            WHERE id = %s
            RETURNING id, title, content, pod_name, created_at, updated_at
            """,
            (payload.title.strip(), payload.content.strip(), pod, note_id),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Note {note_id} not found.")
        conn.commit()
        return {
            "id": row["id"],
            "title": row["title"],
            "content": row["content"],
            "pod_name": row["pod_name"],
            "created_at": row["created_at"].isoformat(),
            "updated_at": row["updated_at"].isoformat(),
            "status": "updated",
        }


@app.delete("/api/notes/{note_id}")
def delete_note(note_id: int):
    with db_cursor() as (conn, cur):
        ensure_schema(conn, cur)
        cur.execute("DELETE FROM notes WHERE id = %s RETURNING id", (note_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Note {note_id} not found.")
        conn.commit()
        return {"id": note_id, "status": "deleted"}
