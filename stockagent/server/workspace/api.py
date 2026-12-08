"""工作区的接口（`/api/workspace/…`，页面用）。存取和规矩在 store.py。

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/workspaces` | 全部工作区 `{workspaces, limit, notice}` |
| POST | `/workspaces` | 新建 `{name, layout, args?, settings?}` |
| GET | `/workspaces/{id}` | 一个 |
| PUT | `/workspaces/{id}` | 改 `{rev, name?, layout?, args?, settings?}`；别处先改过时 409，带着现在的 `current` |
| POST | `/workspaces/{id}/duplicate` | 创建副本 `{name?, layout?, args?, settings?}`（给了的照给的，没给的照原来存着的） |
| DELETE | `/workspaces/{id}` | 删除 |

写操作要带 `X-Requested-With`（全局的 server/auth.py 管）。请求体按 dict 收、自己校验，不用 pydantic 的模型
（旧依赖组合里还是 pydantic 1，见 CLAUDE.md）。
"""

from __future__ import annotations

from typing import Any

from fastapi import Body, HTTPException
from fastapi.responses import JSONResponse

from .store import MAX_WORKSPACES, Conflict, NotFound, WorkspaceError, WorkspaceStore


def register(deps) -> dict:
    store = WorkspaceStore(deps.settings.data_dir)
    deps.app.state.workspace = store
    app = deps.app

    def guarded(fn, *args):
        try:
            return fn(*args)
        except NotFound:
            raise HTTPException(404, "没有这个工作区（可能已经在别处删掉了）") from None
        except WorkspaceError as exc:
            raise HTTPException(400, str(exc)) from None
        except Conflict as exc:
            return JSONResponse({"error": "这个工作区在别处改过了", "current": exc.current}, status_code=409)

    @app.get("/api/workspace/workspaces")
    def list_workspaces():
        return {"workspaces": store.list(), "limit": MAX_WORKSPACES, "notice": store.notice}

    @app.post("/api/workspace/workspaces", status_code=201)
    def create_workspace(body: Any = Body(None)):
        return guarded(store.create, body)

    @app.get("/api/workspace/workspaces/{wid}")
    def get_workspace(wid: str):
        return guarded(store.get, wid)

    @app.put("/api/workspace/workspaces/{wid}")
    def update_workspace(wid: str, body: Any = Body(None)):
        return guarded(store.update, wid, body)

    @app.post("/api/workspace/workspaces/{wid}/duplicate", status_code=201)
    def duplicate_workspace(wid: str, body: Any = Body(None)):
        return guarded(store.duplicate, wid, body)

    @app.delete("/api/workspace/workspaces/{wid}")
    def delete_workspace(wid: str):
        guarded(store.delete, wid)
        return {"deleted": wid}

    return {"features": ["workspace"]}
