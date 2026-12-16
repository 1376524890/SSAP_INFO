"""Opt-in NDJSON for one question. Never forward model tokens or unverified citations."""
import asyncio
from contextvars import ContextVar
from contextlib import contextmanager
import json
from threading import Lock

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

_sink = ContextVar("question_progress", default=None)
_active = {}
_lock = Lock()


def report(message):
    sink = _sink.get()
    if sink:
        sink(message)


@contextmanager
def listening(key):
    sink = _sink.get()
    if not sink:
        yield
        return
    with _lock:
        _active[key] = sink
    try:
        yield
    finally:
        with _lock:
            _active.pop(key, None)


def tool(key, name):
    with _lock:
        sink = _active.get(key)
    if sink:
        if name == "ssap_authorized_data":
            sink("正在核对授权数据")
        elif "insight" in name:
            sink("正在查询统计结果")
        else:
            sink("正在核对检索到的资料和访问权限")


def event(kind, data):
    if kind == "workflow_started":
        report("问答工作流已启动")
    elif kind == "node_started" and data.get("node_type") == "agent":
        report("智能体正在分析问题")
    elif kind == "node_started" and data.get("node_type") == "knowledge-retrieval":
        report("正在检索知识库")
    elif kind == "node_finished" and data.get("node_type") == "agent" and data.get("status") == "succeeded":
        report("智能体已完成分析，正在整理回答")
    elif kind == "message":
        report("正在接收回答")


async def events(handler, *args):
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()
    last = None
    closed = False

    def send(message):
        nonlocal last
        if not closed and last != message:
            last = message
            loop.call_soon_threadsafe(queue.put_nowait, {"stage": message})

    async def run():
        token = _sink.set(send)
        try:
            result = await run_in_threadpool(handler, *args)
            queue.put_nowait({"answer": jsonable_encoder(result)})
        except HTTPException as exc:
            queue.put_nowait({"error": exc.detail if isinstance(exc.detail, str) else "提问未完成，请核对输入",
                              "status": exc.status_code})
        finally:
            _sink.reset(token)
            queue.put_nowait(None)

    task = asyncio.create_task(run())
    try:
        while True:
            packet = await queue.get()
            if packet is None:
                await task
                return
            yield json.dumps(packet, ensure_ascii=False) + "\n"
    finally:
        closed = True
        if not task.done():
            task.cancel()


def stream(handler, *args):
    return StreamingResponse(events(handler, *args), media_type="application/x-ndjson",
                             headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"})
