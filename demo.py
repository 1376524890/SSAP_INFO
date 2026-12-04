import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import psycopg
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

def connect():
    return psycopg.connect(os.environ["DATABASE_URL"])

@asynccontextmanager
async def lifespan(app):
    with connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS feedback (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, category text NOT NULL, note text NOT NULL, created_at timestamptz NOT NULL DEFAULT now())")
    yield

app = FastAPI(lifespan=lifespan)

class Feedback(BaseModel):
    category: Literal["入口", "内容", "其他"]
    note: str = Field(min_length=1, max_length=500, pattern=r"\S")

@app.get("/api/material")
def material():
    source = Path("docs/development.md").read_text()
    section = source.split("### 学生手机网页", 1)[1].split("### 教师电脑网页", 1)[0]
    rows = [line.strip("|").split("|") for line in section.splitlines() if line.startswith("|")][2:]
    return [{"title": row[0], "description": row[1]} for row in rows]

@app.post("/api/feedback", status_code=201)
def feedback(item: Feedback):
    with connect() as db:
        db.execute("INSERT INTO feedback(category, note) VALUES (%s, %s)", (item.category, item.note.strip()))
    return {"saved": True}

@app.get("/api/summary")
def summary():
    with connect() as db:
        rows = db.execute("SELECT category, count(*) FROM feedback GROUP BY category ORDER BY category").fetchall()
    return {"total": sum(count for _, count in rows), "categories": dict(rows)}

app.mount("/", StaticFiles(directory="static", html=True), name="web")
