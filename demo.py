import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
import identity
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

def connect():
    return psycopg.connect(os.environ["DATABASE_URL"])

@asynccontextmanager
async def lifespan(app):
    with connect() as db:
        identity.initialize(db)
        db.execute("CREATE TABLE IF NOT EXISTS feedback (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, category text NOT NULL, note text NOT NULL, created_at timestamptz NOT NULL DEFAULT now())")
    yield

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

@app.middleware("http")
async def private_response(request: Request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-store"
    return response

class Login(BaseModel):
    login: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)

@app.post("/api/login")
def login(item: Login, request: Request, response: Response):
    with connect() as db:
        account_id, role = identity.authenticate(db, item.login.strip(), item.password)
        identity.issue_session(db, account_id, request, response)
    return {"home": identity.HOME[role]}

@app.post("/api/logout")
def logout(request: Request, response: Response):
    with connect() as db:
        db.execute("DELETE FROM sessions WHERE digest=%s", (identity.session_digest(request),))
    response.delete_cookie(identity.COOKIE)
    return {"logged_out": True}

@app.get("/api/me")
def me(user=Depends(identity.current)):
    if not user:
        raise HTTPException(401, "请登录")
    return user

@app.get("/health/ready")
def ready():
    with connect() as db:
        db.execute("SELECT 1").fetchone()
    return {"ready": True}


class Feedback(BaseModel):
    category: Literal["入口", "内容", "其他"]
    note: str = Field(min_length=1, max_length=500, pattern=r"\S")

@app.get("/api/material")
def material(user=Depends(identity.require_role('student'))):
    source = Path("docs/development.md").read_text()
    section = source.split("### 学生手机网页", 1)[1].split("### 教师电脑网页", 1)[0]
    rows = [line.strip("|").split("|") for line in section.splitlines() if line.startswith("|")][2:]
    return [{"title": row[0], "description": row[1]} for row in rows]

@app.post("/api/feedback", status_code=201)
def feedback(item: Feedback, user=Depends(identity.require_role('student'))):
    with connect() as db:
        db.execute("INSERT INTO feedback(category, note) VALUES (%s, %s)", (item.category, item.note.strip()))
    return {"saved": True}

@app.get("/api/summary")
def summary(user=Depends(identity.require_role('teacher'))):
    with connect() as db:
        rows = db.execute("SELECT category, count(*) FROM feedback GROUP BY category ORDER BY category").fetchall()
    return {"total": sum(count for _, count in rows), "categories": dict(rows)}

app.mount("/assets", StaticFiles(directory="static/assets"), name="assets")

@app.get("/login")
def login_page(user=Depends(identity.current)):
    if user:
        return RedirectResponse(user["home"], status_code=303)
    return FileResponse("static/login/index.html")

@app.get("/{path:path}")
def page(path: str, user=Depends(identity.current)):
    if not user:
        return RedirectResponse("/login", status_code=303)
    home = user["home"]
    if "/" + path != home:
        return RedirectResponse(home, status_code=303)
    return FileResponse("static" + home + "index.html")
