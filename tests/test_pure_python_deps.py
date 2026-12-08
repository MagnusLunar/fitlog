"""验证应用不依赖 fastapi / pydantic / openai（纯 Python 兼容层与依赖隔离测试）。"""

from __future__ import annotations

import sys

import pytest

from app.web import APIRouter, App, Depends, Form, JSONResponse, Request, Response, TestClient


def test_no_forbidden_third_party_modules_loaded(client):
    """导入 app.main 并跑完页面请求后，sys.modules 中绝不能出现被移除的编译/非纯 Python 依赖。"""
    resp = client.get("/healthz")
    assert resp.status_code == 200
    page = client.get("/")
    assert page.status_code == 200

    forbidden = ("fastapi", "pydantic", "pydantic_core", "openai", "jiter")
    loaded = [
        mod
        for mod in sys.modules
        if any(mod == pkg or mod.startswith(pkg + ".") for pkg in forbidden)
    ]
    assert loaded == [], f"意外加载了已移除的依赖模块：{loaded}"


def test_web_compat_dependency_caching_and_cleanup():
    events: list[str] = []

    def gen_resource():
        events.append("open")
        try:
            yield {"id": 1}
        finally:
            events.append("close")

    def sub_dep(res=Depends(gen_resource)):
        events.append("sub")
        return res

    router = APIRouter(prefix="/demo", dependencies=[Depends(sub_dep)])

    @router.get("/item/{item_id}")
    def get_item(
        request: Request,
        item_id: int,
        q: str = "",
        opt: int | None = None,
        res=Depends(gen_resource),
        res2=Depends(sub_dep),
    ):
        assert res is res2
        return JSONResponse({"item_id": item_id, "q": q, "opt": opt, "path": request.url.path})

    @router.post("/submit")
    def submit(name: str = Form(), tag: str = Form("default")):
        return JSONResponse({"name": name, "tag": tag})

    @router.get("/bad-return")
    def bad_return():
        return {"raw": "dict"}

    app = App()
    app.include_router(router)

    with TestClient(app, raise_server_exceptions=False) as c:
        r1 = c.get("/demo/item/42?q=hi&opt=7")
        assert r1.status_code == 200
        assert r1.json() == {"item_id": 42, "q": "hi", "opt": 7, "path": "/demo/item/42"}
        # 同一请求中 gen_resource 和 sub_dep 各只执行一次，请求结束触发 finally
        assert events == ["open", "sub", "close"]

        # 路径参数不是整数 → 422
        assert c.get("/demo/item/not-an-int").status_code == 422
        # 可选 int 传空字符串 → None，传非数字 → 422
        assert c.get("/demo/item/1?opt=").json()["opt"] is None
        assert c.get("/demo/item/1?opt=abc").status_code == 422

        # 表单必填缺失 → 422；提供必填字段时可选字段取默认值
        assert c.post("/demo/submit", data={}).status_code == 422
        r2 = c.post("/demo/submit", data={"name": "apple"})
        assert r2.status_code == 200 and r2.json() == {"name": "apple", "tag": "default"}

        # 路由返回非 Response 会明确报错
        assert c.get("/demo/bad-return").status_code == 500
