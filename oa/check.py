"""Run inside the reader image with python check.py."""
import asyncio
import sys

from reader import start, state, INDEX, SESSIONS, allowed, waiting, app, dispose, lifespan, login_page, open_session, parse_rows


async def check():
    assert allowed("https://ywwg.cufe.edu.cn/login/casCallback/EsISM0f4/", INDEX)
    assert allowed("https://i.cufe.edu.cn/ywtb-portal/standardcufe/index.html", INDEX)
    assert allowed("https://ie.cufe.edu.cn/", INDEX)
    assert allowed("https://ywwg.cufe.edu.cn/", "https://ie.cufe.edu.cn/")
    assert allowed("https://cufe.edu.cn/", INDEX)
    assert not allowed("https://i.cufe.edu.cn.example.org/", INDEX)
    assert not allowed("https://cufe.edu.cn.example.org/", INDEX)
    assert not allowed("http://i.cufe.edu.cn/", INDEX)
    assert login_page("https://authserver.cufe.edu.cn/authserver/login")
    assert not login_page("https://oa.cufe.edu.cn/authserver/login")
    assert "-6224377827511548319" in parse_rows([
        ("bulView('-6224377827511548319')", "2026-2027学年第一学期第16周会议、活动安排表", "学校办公室")
    ])
    async with lifespan(app):
        a = await open_session("first")
        b = await open_session("second")
        assert waiting(a)["stage"] == "waiting"
        assert a.context is not b.context
        assert not await a.context.cookies()
        if "--school" in sys.argv:
            # Read the unauthenticated landing state only. Never emit URLs, cookies or HTML.
            await start(a)
            for _ in range(15):
                view = await state(a)
                if view["stage"] != "waiting":
                    break
                await asyncio.sleep(1)
            print("OA", a.navigation_status, view["stage"], view.get("reason", ""))
        await dispose("first", a)
        assert not b.page.is_closed()
        await dispose("second", b)
        assert not SESSIONS
        print("Chromium", app.state.browser.version, "session isolation and disposal passed")


if __name__ == "__main__":
    asyncio.run(check())
