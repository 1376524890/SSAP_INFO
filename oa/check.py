"""Run inside the reader image with python check.py."""
import asyncio
import sys
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fastapi import HTTPException

from reader import (INDEX, OA, SESSIONS, allowed, app, attsdata_links, checked_pdf, dispose, expired,
                    first_query, lifespan, login_address, login_page, lost_answer, notice_key, open_session,
                    parse_page, start, state, waiting)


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
    assert notice_key(OA + "/seeyon/bulData.do?method=bulView&bulId=-123&from=list") == "-123"
    assert not notice_key(OA + "/seeyon/bulData.do?method=bulIndex")
    assert lost_answer("<html>被迫下线</html>".encode(), "text/html")
    assert not lost_answer(b"%PDF-1.7", "application/pdf")
    assert login_address("https://authserver.cufe.edu.cn/authserver/login?service=x")
    sample = [
        {"filename": "通知.pdf", "fileUrl": "f1", "extension": "pdf", "mimeType": "application/pdf", "v": "7"},
        {"filename": "附件.zip", "fileUrl": "f2", "extension": "zip", "mimeType": "application/zip"},
        {"filename": "海报.jpg", "fileUrl": "f3", "extension": "jpg", "mimeType": "image/jpeg"},
    ]
    links = attsdata_links("<span attsdata='" + json.dumps(sample, ensure_ascii=False) + "'></span>")
    assert [(item_id, name) for item_id, _, name in links] == [("f1", "通知.pdf"), ("f2", "附件.zip")]
    assert "fileDownload.do" in links[0][1] and "fileUpload.do" in links[1][1]
    if "--pdf" in sys.argv:
        index = sys.argv.index("--pdf")
        content = Path(sys.argv[index + 1]).read_bytes()
        pages = int(sys.argv[index + 2])
        assert checked_pdf(content, pages).body == content
        try:
            checked_pdf(content, pages + 1)
        except HTTPException as exc:
            assert exc.status_code == 422
        else:
            raise AssertionError("Incomplete print accepted")
        print("PDF page count verified", pages)
    if "--har" in sys.argv:
        entries = json.loads(Path(sys.argv[sys.argv.index("--har") + 1]).read_bytes())["log"]["entries"]
        checked = 0
        for entry in entries:
            request = entry["request"]
            body = request.get("postData", {}).get("text", "")
            if (urlsplit(request["url"]).path != "/seeyon/ajax.do"
                    or parse_qs(body).get("managerMethod") != ["findBulDatas"]):
                continue
            response = entry["response"]
            assert response["status"] == 200
            assert first_query(body)["condition"] == "publishDate"
            data = json.loads(response["content"]["text"])
            total, items = parse_page(data, 1)
            assert len(items) == min(20, total)
            assert list(items) == [str(row["id"]) for row in data["list"]]
            assert data["pages"] == (total + 19) // 20
            print("OA HAR", len(items), "of", total, "pages", data["pages"])
            # A server repeating page one on a later request must never complete the job.
            try:
                parse_page(data, 2)
            except HTTPException as error:
                assert error.status_code == 422
            else:
                raise AssertionError("Repeated first page accepted")
            checked += 1
        assert checked
    async with lifespan(app):
        a = await open_session("first")
        b = await open_session("second")
        assert waiting(a)["stage"] == "waiting"
        assert a.context is not b.context
        assert not expired(a) and not expired(b)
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
