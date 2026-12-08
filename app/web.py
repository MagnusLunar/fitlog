"""基于 Starlette 的轻量 Web 兼容层，替代 FastAPI 中本项目用到的最小子集。

为什么不用 FastAPI：
- 后续计划通过 Chaquopy 把 fitlog 打包进安卓 APP，但 FastAPI 强依赖 pydantic>=2.9，
  其底层编译扩展 pydantic-core 没有安卓版（arm64-v8a）轮子。
- Starlette 本身是纯 Python，fitlog 用到的路由、依赖注入和表单取值写法很简单，
  用这个小模块封装后，路由层基本只需要改 import 即可无缝脱离 FastAPI。

支持的写法：
- ``App``（继承 ``starlette.applications.Starlette``）：``include_router(router, dependencies=[...])``、
  ``exception_handler(...)``、``add_middleware(...)``、``mount(...)``、``lifespan``。
- ``APIRouter(prefix="", dependencies=[...])``：``@router.get(path)`` / ``@router.post(path)``。
- 参数注入（在注册路由时通过 ``inspect.signature`` 预先解析，请求期不再反射）：
  - ``request: Request``：注入当前 Starlette ``Request``。
  - ``x = Depends(fn)``：支持普通同步函数、``async`` 函数、同步 / 异步生成器函数
    （请求结束时执行 ``finally``），支持依赖嵌套 ``Depends``，同一请求中同一个依赖只执行一次。
  - 路径参数（名字出现在路径 ``{param}`` 中）：支持 ``str`` / ``int``。
  - 查询参数（其余非 Request / Depends / Form 参数）：支持 ``str`` / ``int`` / ``int | None``，
    有默认值则可选，无默认值则必填。
  - 表单参数（``x: str = Form(...)``）：支持默认值或必填，支持 ``str`` / ``int`` / ``int | None``。
- 同步路由函数在线程池执行（``run_in_threadpool``），异步路由函数直接 ``await``。
- 路径 / 查询 / 表单缺失必填参数或类型转换失败返回 HTTP 422（与 FastAPI 一致）。
- 路由函数必须直接返回 ``Response``（或模板渲染结果 ``HTMLResponse`` 等）。

不支持的写法（有意省略，保持简单）：
- 不自动把 ``dict`` / ``list`` / dataclass 转成 JSON 响应（请显式返回 ``JSONResponse``）。
- 不支持请求体 JSON 模型解析、OpenAPI / Swagger 文档生成、WebSocket、Cookie / Header 注入、
  ``Annotated[...]`` 语法、``BackgroundTasks`` 或 ``Depends(..., use_cache=False)``。
"""

from __future__ import annotations

import inspect
import re
import types
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Union, get_args, get_origin, get_type_hints

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates
from starlette.testclient import TestClient

__all__ = [
    "APIRouter",
    "App",
    "Depends",
    "FileResponse",
    "Form",
    "HTMLResponse",
    "HTTPException",
    "JSONResponse",
    "Jinja2Templates",
    "RedirectResponse",
    "Request",
    "Response",
    "StaticFiles",
    "TestClient",
    "http_exception_handler",
]

_UNSET = object()
_PATH_PARAM_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?::[^}]+)?\}")
_NO_BODY_STATUSES = {204, 304}


class Depends:
    """标记路由或依赖函数的参数需要通过依赖注入求解。"""

    def __init__(self, dependency: Callable[..., Any]) -> None:
        self.dependency = dependency

    def __repr__(self) -> str:
        name = getattr(self.dependency, "__name__", repr(self.dependency))
        return f"Depends({name})"


class Form:
    """标记参数从 HTML 表单（``request.form()``）读取。"""

    def __init__(self, default: Any = _UNSET) -> None:
        self.default = default

    def __repr__(self) -> str:
        return "Form()" if self.default is _UNSET else f"Form({self.default!r})"


@dataclass(frozen=True)
class _ParamSpec:
    name: str
    kind: str  # "request" | "depends" | "path" | "query" | "form"
    target_type: str = "str"  # "str" | "int" | "optional_int"
    default: Any = _UNSET
    dep_plan: _CallPlan | None = None


@dataclass(frozen=True)
class _CallPlan:
    func: Callable[..., Any]
    is_async: bool
    is_gen: bool
    is_async_gen: bool
    params: tuple[_ParamSpec, ...]


def _classify_scalar_type(annotation: Any) -> str:
    """识别支持的标量参数类型：str、int、int | None。"""
    if annotation is inspect.Parameter.empty or annotation is str or annotation == "str":
        return "str"
    if annotation is int or annotation == "int":
        return "int"
    if isinstance(annotation, str):
        cleaned = annotation.replace(" ", "")
        if cleaned in ("int|None", "None|int", "Optional[int]"):
            return "optional_int"
        return "str"
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        args = set(get_args(annotation))
        if args == {int, type(None)}:
            return "optional_int"
        if args == {str, type(None)}:
            return "str"
    raise TypeError(f"app.web 暂不支持的参数类型标注：{annotation!r}")


def _is_request_annotation(annotation: Any) -> bool:
    if annotation is Request:
        return True
    if isinstance(annotation, str) and annotation.strip() == "Request":
        return True
    if isinstance(annotation, type) and issubclass(annotation, Request):
        return True
    return False


def _resolve_hints(func: Callable[..., Any]) -> dict[str, Any]:
    try:
        return get_type_hints(func)
    except Exception:  # noqa: BLE001  某些函数标注了仅用于类型检查的名称
        return {}


def _compile_callable(
    func: Callable[..., Any],
    path_params: set[str],
    compiled: dict[tuple[Callable[..., Any], frozenset[str]], _CallPlan] | None = None,
) -> _CallPlan:
    if compiled is None:
        compiled = {}
    key = (func, frozenset(path_params))
    if key in compiled:
        return compiled[key]

    sig = inspect.signature(func)
    hints = _resolve_hints(func)
    specs: list[_ParamSpec] = []

    for name, param in sig.parameters.items():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            raise TypeError(f"路由或依赖函数 {func.__name__} 不支持 *args / **kwargs")
        annotation = hints.get(name, param.annotation)
        default = param.default

        if isinstance(default, Depends):
            dep_plan = _compile_callable(default.dependency, path_params, compiled)
            specs.append(_ParamSpec(name=name, kind="depends", dep_plan=dep_plan))
        elif isinstance(default, Form):
            target = _classify_scalar_type(annotation)
            specs.append(_ParamSpec(name=name, kind="form", target_type=target, default=default.default))
        elif _is_request_annotation(annotation):
            specs.append(_ParamSpec(name=name, kind="request"))
        elif name in path_params:
            target = _classify_scalar_type(annotation)
            specs.append(_ParamSpec(name=name, kind="path", target_type=target))
        else:
            target = _classify_scalar_type(annotation)
            param_default = _UNSET if default is inspect.Parameter.empty else default
            specs.append(_ParamSpec(name=name, kind="query", target_type=target, default=param_default))

    plan = _CallPlan(
        func=func,
        is_async=inspect.iscoroutinefunction(func),
        is_gen=inspect.isgeneratorfunction(func),
        is_async_gen=inspect.isasyncgenfunction(func),
        params=tuple(specs),
    )
    compiled[key] = plan
    return plan


def _convert_value(raw: str, spec: _ParamSpec) -> Any:
    if spec.target_type == "str":
        return raw
    if spec.target_type == "optional_int":
        if raw == "":
            return None
        try:
            return int(raw)
        except ValueError:
            raise HTTPException(status_code=422, detail=f"参数 {spec.name} 必须是整数") from None
    # target_type == "int"
    try:
        return int(raw)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"参数 {spec.name} 必须是整数") from None


@asynccontextmanager
async def _enter_sync_generator(func: Callable[..., Any], kwargs: dict[str, Any]):
    gen = func(**kwargs)
    value = await run_in_threadpool(next, gen)
    try:
        yield value
    except BaseException as exc:
        def _throw() -> None:
            try:
                gen.throw(exc)
            except StopIteration:
                return
            except BaseException as exc2:
                if exc2 is not exc:
                    raise

        await run_in_threadpool(_throw)
        raise
    else:
        def _finish() -> None:
            try:
                next(gen)
            except StopIteration:
                return

        await run_in_threadpool(_finish)


@asynccontextmanager
async def _enter_async_generator(func: Callable[..., Any], kwargs: dict[str, Any]):
    agen = func(**kwargs)
    value = await agen.__anext__()
    try:
        yield value
    except BaseException as exc:
        try:
            await agen.athrow(exc)
        except StopAsyncIteration:
            pass
        except BaseException as exc2:
            if exc2 is not exc:
                raise
        raise
    else:
        try:
            await agen.__anext__()
        except StopAsyncIteration:
            pass


async def _resolve_kwargs(
    plan: _CallPlan,
    request: Request,
    stack: AsyncExitStack,
    dep_cache: dict[Callable[..., Any], Any],
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    form_cache = None

    for spec in plan.params:
        if spec.kind == "request":
            kwargs[spec.name] = request
        elif spec.kind == "depends":
            assert spec.dep_plan is not None
            kwargs[spec.name] = await _eval_dependency(spec.dep_plan, request, stack, dep_cache)
        elif spec.kind == "path":
            if spec.name not in request.path_params:
                raise HTTPException(status_code=422, detail=f"缺少路径参数 {spec.name}")
            kwargs[spec.name] = _convert_value(str(request.path_params[spec.name]), spec)
        elif spec.kind == "query":
            if spec.name in request.query_params:
                kwargs[spec.name] = _convert_value(request.query_params[spec.name], spec)
            elif spec.default is not _UNSET:
                kwargs[spec.name] = spec.default
            else:
                raise HTTPException(status_code=422, detail=f"缺少必填参数 {spec.name}")
        elif spec.kind == "form":
            if form_cache is None:
                form_cache = await request.form()
            if spec.name in form_cache:
                raw = form_cache.get(spec.name)
                if isinstance(raw, str):
                    kwargs[spec.name] = _convert_value(raw, spec)
                else:
                    kwargs[spec.name] = raw
            elif spec.default is not _UNSET:
                kwargs[spec.name] = spec.default
            else:
                raise HTTPException(status_code=422, detail=f"缺少必填表单字段 {spec.name}")
    return kwargs


async def _eval_dependency(
    plan: _CallPlan,
    request: Request,
    stack: AsyncExitStack,
    dep_cache: dict[Callable[..., Any], Any],
) -> Any:
    if plan.func in dep_cache:
        return dep_cache[plan.func]

    kwargs = await _resolve_kwargs(plan, request, stack, dep_cache)
    if plan.is_gen:
        value = await stack.enter_async_context(_enter_sync_generator(plan.func, kwargs))
    elif plan.is_async_gen:
        value = await stack.enter_async_context(_enter_async_generator(plan.func, kwargs))
    elif plan.is_async:
        value = await plan.func(**kwargs)
    else:
        value = await run_in_threadpool(plan.func, **kwargs)

    dep_cache[plan.func] = value
    return value


def _build_endpoint(endpoint_plan: _CallPlan, dep_plans: tuple[_CallPlan, ...]):
    async def _handler(request: Request) -> Response:
        async with AsyncExitStack() as stack:
            dep_cache: dict[Callable[..., Any], Any] = {}
            for dep in dep_plans:
                await _eval_dependency(dep, request, stack, dep_cache)
            kwargs = await _resolve_kwargs(endpoint_plan, request, stack, dep_cache)
            if endpoint_plan.is_async:
                response = await endpoint_plan.func(**kwargs)
            else:
                response = await run_in_threadpool(endpoint_plan.func, **kwargs)
            if not isinstance(response, Response):
                raise TypeError(
                    f"路由函数 {endpoint_plan.func.__name__} 必须返回 Response，"
                    f"实际返回了 {type(response).__name__}（需要 JSON 时请显式返回 JSONResponse）"
                )
            return response

    _handler.__name__ = endpoint_plan.func.__name__
    return _handler


def _join_path(prefix: str, path: str) -> str:
    if not prefix:
        return path
    if not path:
        return prefix
    return prefix.rstrip("/") + "/" + path.lstrip("/")


@dataclass(frozen=True)
class _RouteDef:
    path: str
    methods: tuple[str, ...]
    endpoint: Callable[..., Any]
    dependencies: tuple[Depends, ...]


class APIRouter:
    """收集一组路由及其公共前缀与依赖，通过 ``App.include_router`` 挂载到应用上。"""

    def __init__(
        self,
        *,
        prefix: str = "",
        dependencies: Sequence[Depends] | None = None,
    ) -> None:
        self.prefix = prefix
        self.dependencies: tuple[Depends, ...] = tuple(dependencies or ())
        self.routes: list[_RouteDef] = []

    def _add(
        self,
        path: str,
        methods: Sequence[str],
        endpoint: Callable[..., Any],
        dependencies: Sequence[Depends] | None = None,
    ) -> Callable[..., Any]:
        full_path = _join_path(self.prefix, path)
        deps = self.dependencies + tuple(dependencies or ())
        self.routes.append(_RouteDef(path=full_path, methods=tuple(methods), endpoint=endpoint, dependencies=deps))
        return endpoint

    def get(
        self,
        path: str,
        *,
        dependencies: Sequence[Depends] | None = None,
        include_in_schema: bool = True,  # noqa: ARG002  兼容原装饰器写法，无 OpenAPI 文档
    ):
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            return self._add(path, ("GET",), func, dependencies=dependencies)

        return decorator

    def post(
        self,
        path: str,
        *,
        dependencies: Sequence[Depends] | None = None,
        include_in_schema: bool = True,  # noqa: ARG002
    ):
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            return self._add(path, ("POST",), func, dependencies=dependencies)

        return decorator


async def http_exception_handler(_request: Request, exc: HTTPException) -> Response:
    """默认 HTTP 异常处理：与原 FastAPI 行为一致，返回 JSON ``{"detail": ...}``。"""
    headers = getattr(exc, "headers", None)
    if exc.status_code in _NO_BODY_STATUSES:
        return Response(status_code=exc.status_code, headers=headers)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=headers)


class App(Starlette):
    """基于 Starlette 的应用类，补充 ``include_router`` 与 ``exception_handler`` 装饰器。"""

    def __init__(self, *, lifespan=None, debug: bool = False) -> None:
        super().__init__(debug=debug, lifespan=lifespan)

    def include_router(
        self,
        router: APIRouter,
        *,
        dependencies: Sequence[Depends] | None = None,
    ) -> None:
        app_deps = tuple(dependencies or ())
        compiled: dict[tuple[Callable[..., Any], frozenset[str]], _CallPlan] = {}
        for route_def in router.routes:
            path_params = set(_PATH_PARAM_RE.findall(route_def.path))
            all_deps = app_deps + route_def.dependencies
            dep_plans = tuple(_compile_callable(d.dependency, path_params, compiled) for d in all_deps)
            endpoint_plan = _compile_callable(route_def.endpoint, path_params, compiled)
            handler = _build_endpoint(endpoint_plan, dep_plans)
            self.router.routes.append(
                Route(route_def.path, endpoint=handler, methods=list(route_def.methods))
            )

    def exception_handler(self, exc_class_or_status_code: int | type[Exception]):
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            self.add_exception_handler(exc_class_or_status_code, func)
            return func

        return decorator
