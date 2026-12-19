"""模块注册表：功能模块各自在自己的包里挂路由，这里统一装到应用上。

为什么有这一层（2026-12-08，终端版改造）：
- 几个模块同时在写，各自只动自己的包，不用都去改 `server/app.py`；
- 一个模块起不来（导入报错、注册报错）不拖累别的：原因记下来，`GET /api/modules` 看得到，
  页面在那个模块的入口上标出来。这个做法取自 TalyxTerminal（Apache-2.0）的
  "模块的健康状况由平台显示"，没有用它的代码，出处见 `docs/REUSE_LOG.md`。

怎么加一个模块：
1. 在 `MODULES` 里加一行 `(id, 名字, 包路径)`；
2. 包里放 `api.py`，里面有 `register(deps)`：
   - 用 `deps.app` 挂路由，路径一律 `/api/<id>/…`。登录检查、安全响应头由应用的全局中间件管，不用自己做；
   - 自己的数据存在 `deps.settings.data_dir` 下自己的文件里（比如 `<id>.db`），不改 `stockagent/store.py`；
   - 可以返回一个 dict，三个键都可省：
       `features`  加进 `/api/status` 的 features，页面据此显示入口；
       `tools`     给工具目录（`server/agent_api`）的工具，一项一个 dict：
                   `name`、`title`、`description`、`effects`（副作用标签，只有一套：`server/agent_api/catalog.py` 的
                   `EFFECTS`，`read` / `write` / `delete` / `code` / `external` / `funds` 里的几个；只读的就标 `["read"]`）、
                   `input_schema`（JSON Schema）、`handler`（`callable(args: dict) -> 能转成 JSON 的东西`）；
       `close`     应用关闭时调用的函数。
3. 包里还没有 `api.py` 的模块算"还没做"，不算故障。

运行当中装上、卸下一个模块（用户从文件安装的模块，`server/runtime` 用）：`deps.registry.add(deps, id, 名字, 包路径)`
和 `deps.registry.remove(id)`。`add` 会把新路由挪到应用的兜底路由前面（不然会被"接口不存在"挡住），
`remove` 把这个模块挂的路由摘掉并调用它的 `close`。自带的模块（`MODULES` 里的）不能 `remove`。

模块之间不互相 import，要打招呼走这里的三样东西：
- `deps.registry.read(工具名, 参数)`：调另一个**自带**模块登记的**只读**工具，拿它的数（比如图表的警报在后台算，要行情模块
  录下来的分笔）。只认标签正好是 `["read"]` 的——会改、会删、跑代码、往外发的工具不能这样调，那些只能走会先问用户的
  那条路（docs/terminal-plan.md 8.10）。用户从文件装的模块登记的工具默认也调不到：标签是它自己报的、核对不了，而自带模块的
  只读工具助手不问就能调，它们转手取数时不能落到装上的模块头上（重名时也只认自带的那个）。装上的模块要取另一个装上的
  模块给的数（清单里 `requires` 了它），调的时候自己写明 `installed=True`；自带模块的代码里不许这样写，测试查着。
  那个模块没装、没起来、工具改了名，抛 `ToolUnavailable`：调用的一方退回自己的
  办法，并且在结果里说清楚是退回的。在处理请求、跑定时任务的当时调，别在 `register()` 里调（那时别的模块可能还没装上）。
  这样调不记进工具的调用记录（那份记录是给助手和外部 AI 的调用看的）。
- `deps.events`：`publish(topic, payload)` / `subscribe(topic, fn)`。同步调用，处理函数出错只记日志，不影响发布的一方。
  话题名用 `<模块 id>.<事件>`，比如 `chart.alert_fired`。
- `deps.scheduler`：`every(seconds, fn, name)` 登记一件定时做的事。只有真正启动服务时（`deps.live`）才跑，
  测试里不跑——测试直接调那个函数。定时任务里取行情要自己照顾限流（见 CLAUDE.md 数据源那一条）。
"""

from __future__ import annotations

import contextlib
import importlib
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger(__name__)

# (id, 名字, 包路径)。顺序就是 /api/modules 里的顺序。
# 运行环境要一直排最后：它启动时把用户从文件装的模块装回来，那一刻自带模块的接口都得已经挂上，
# "新模块的 id 撞没撞已有接口"才查得全（docs/tx-runtime-notes.md 第 7 节）。加模块时加在它前面，测试钉着。
MODULES: list[tuple[str, str, str]] = [
    ("pa", "价格行为", "stockagent.server.pa"),
    ("agent_api", "工具接口", "stockagent.server.agent_api"),
    ("market", "行情", "stockagent.server.market"),
    ("chart", "图表", "stockagent.server.chart"),
    ("research", "量化研究", "stockagent.server.research"),
    ("agent", "助手", "stockagent.server.agent"),
    ("workspace", "工作区", "stockagent.server.workspace"),
    ("pulse", "盘面", "stockagent.server.pulse"),              # 涨停梯队、龙虎榜、资金流向（docs/qpan-plan.md 3.2）
    ("review", "复盘", "stockagent.server.review"),            # 每日复盘、个股体检（docs/qpan-plan.md 3.3）
    ("runtime", "运行环境", "stockagent.server.runtime"),      # 笔记本、跑 Python 的工作进程、从文件装模块
]


class EventBus:
    """进程内的事件：发布的一方不用知道谁在听。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[str, list[Callable[[dict], Any]]] = {}

    def subscribe(self, topic: str, fn: Callable[[dict], Any]) -> None:
        with self._lock:
            self._subs.setdefault(topic, []).append(fn)

    def publish(self, topic: str, payload: dict | None = None) -> int:
        """返回成功处理的个数。处理函数抛的异常只记日志。"""
        with self._lock:
            subs = list(self._subs.get(topic, ()))
        done = 0
        for fn in subs:
            try:
                fn(dict(payload or {}))
                done += 1
            except Exception:                                   # noqa: BLE001 —— 听的一方出错不该连累发布的一方
                log.exception("事件 %s 的处理函数出错", topic)
        return done


@dataclass
class _Job:
    name: str
    seconds: float
    fn: Callable[[], Any]
    due: float = 0.0


class Scheduler:
    """一个后台线程，按间隔依次跑登记的事。出错只记日志，下一轮照常。"""

    TICK = 1.0          # 多久看一次有没有到点的

    def __init__(self) -> None:
        self._jobs: list[_Job] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def every(self, seconds: float, fn: Callable[[], Any], name: str) -> None:
        if seconds < 1:
            raise ValueError("定时间隔不能小于 1 秒")
        with self._lock:
            self._jobs.append(_Job(name, float(seconds), fn, time.monotonic() + float(seconds)))

    def jobs(self) -> list[dict]:
        with self._lock:
            return [{"name": j.name, "seconds": j.seconds} for j in self._jobs]

    def run_due(self, now: float | None = None) -> list[str]:
        """跑一遍到点的，返回跑了哪些。后台线程用它，测试也可以直接调。"""
        now = time.monotonic() if now is None else now
        with self._lock:
            due = [j for j in self._jobs if j.due <= now]
        ran = []
        for job in due:
            try:
                job.fn()
            except Exception:                                   # noqa: BLE001
                log.exception("定时任务 %s 出错", job.name)
            job.due = time.monotonic() + job.seconds
            ran.append(job.name)
        return ran

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="module-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.TICK):
            self.run_due()


@dataclass
class Deps:
    """交给每个模块的东西。类型见 `server/app.py` 的 `create_app`。"""
    app: Any                    # FastAPI
    settings: Any               # config.Settings
    store: Any                  # store.Store（原有的库：自选股、对话、回测记录、选股记录）
    ctx: Any                    # tools.ToolContext
    profiles: Any               # aiprofile.ProfileStore
    brain: Any                  # brain.Brain
    chat: Any                   # chat.ChatService
    live: bool = False          # 真正启动服务时为 True；测试里是 False
    events: EventBus = field(default_factory=EventBus)
    scheduler: Scheduler = field(default_factory=Scheduler)
    registry: "Registry | None" = None      # 装好以后填上，模块可以在处理请求时看别的模块（比如工具目录要汇总各模块的工具）


@dataclass
class ModuleState:
    id: str
    name: str
    package: str
    present: bool = False       # 包里有没有 api.py
    ok: bool = False
    error: str = ""             # 起不来的原因，一句话；完整的堆栈在日志里
    features: list[str] = field(default_factory=list)
    tools: list[dict] = field(default_factory=list)
    close: Callable[[], Any] | None = None
    builtin: bool = True        # MODULES 里的；用户装的是 False
    routes: list = field(default_factory=list)      # 这个模块挂上去的路由，卸下时摘掉

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "present": self.present, "ok": self.ok, "builtin": self.builtin,
                "error": self.error, "features": list(self.features), "tools": [t.get("name") for t in self.tools]}


class ToolUnavailable(Exception):
    """`Registry.read` 要的工具调不了：没有这个工具（提供它的模块没装、没起来、工具改了名），或者它不是只读的。

    特意不继承 LookupError：工具自己抛的 KeyError 不该被当成"没有这个工具"悄悄退回。"""


class Registry:
    def __init__(self, states: list[ModuleState]) -> None:
        self.states = states
        self._lock = threading.RLock()

    def features(self) -> list[str]:
        out: list[str] = []
        for s in self.states:
            for f in s.features:
                if s.ok and f not in out:
                    out.append(f)
        return out

    def tools(self) -> list[dict]:
        return [t for s in self.states if s.ok for t in s.tools]

    def read(self, name: str, args: dict | None = None, *, installed: bool = False) -> Any:
        """调另一个模块登记的只读工具，返回它给的东西。模块之间取数走这里（见文件开头）。

        只认标签正好是 `["read"]` 的，而且默认只认自带模块（`MODULES` 里的）登记的。用户从文件装的模块，标签是它自己报的、
        核对不了：自带模块的只读工具助手不问就能调，它们转手取数时不能落到装上的模块头上（方案 8.10 最后一条：没有把关的
        路上不能因为它自称只读就放行），所以默认调不到，和自带的重名时也轮不到它。装上的模块之间互相取数，调用的一方自己
        写明 `installed=True`（这时重名的仍然先认自带的）。调不了抛 `ToolUnavailable`；工具自己报的错原样抛出。"""
        # 有哪些工具仍然只问 self.tools()（测试里拿它换掉、藏起某个模块的工具）；是不是装上的模块的，看它是不是那些模块手里的那一项
        theirs = {id(t) for s in list(self.states) if not s.builtin for t in s.tools}
        found = [t for t in self.tools() if t.get("name") == name]
        spec = next((t for t in found if id(t) not in theirs), None)
        if spec is None and found:
            if not installed:
                raise ToolUnavailable(f"{name} 是用户自己装的模块的工具（标签是它自己报的、核对不了），自带的模块不能直接调；"
                                      "装上的模块之间互相取数要写明 installed=True")
            spec = found[0]
        if spec is None:
            raise ToolUnavailable(f"没有叫 {name} 的工具（提供它的模块没装上或者没起来）")
        if list(spec.get("effects") or []) != ["read"]:
            raise ToolUnavailable(f"{name} 不是只读的工具，不能从别的模块直接调")
        handler = spec.get("handler")
        if not callable(handler):
            raise ToolUnavailable(f"{name} 没有处理函数")
        return handler(dict(args or {}))

    def get(self, module_id: str) -> ModuleState | None:
        return next((s for s in self.states if s.id == module_id), None)

    def public(self) -> list[dict]:
        return [s.public() for s in self.states]

    def close(self) -> None:
        for s in self.states:
            _close(s)

    def add(self, deps: "Deps", module_id: str, name: str, package: str) -> ModuleState:
        """运行当中装上一个模块。id 重复、或者起不来，都不抛异常：看返回的 state.ok / state.error。"""
        with self._lock:
            if self.get(module_id) is not None:
                state = ModuleState(module_id, name, package, present=True, builtin=False)
                state.error = f"已经有一个叫 {module_id} 的模块"
                return state
            state = ModuleState(module_id, name, package, builtin=False)
            _load(state, deps)
            if state.ok:
                _before_fallback(deps.app, state.routes)
            else:
                _drop_routes(deps.app, state.routes)            # 起到一半失败的，别留半截路由
                state.routes = []
            self.states.append(state)
            return state

    def remove(self, deps: "Deps", module_id: str) -> bool:
        """卸下一个运行当中装上的模块：摘路由、调 close。自带的模块不让卸。"""
        with self._lock:
            state = self.get(module_id)
            if state is None or state.builtin:
                return False
            _drop_routes(deps.app, state.routes)
            _close(state)
            self.states.remove(state)
            return True


def _close(state: ModuleState) -> None:
    if state.close is not None:
        try:
            state.close()
        except Exception:                                       # noqa: BLE001
            log.exception("模块 %s 关闭时出错", state.id)


FALLBACK_PATH = "/api/{rest:path}"          # server/app.py 里"接口不存在"的兜底路由


def _drop_routes(app: Any, routes: list) -> None:
    gone = {id(r) for r in routes}
    app.router.routes[:] = [r for r in app.router.routes if id(r) not in gone]


def _before_fallback(app: Any, routes: list) -> None:
    """把这些路由挪到兜底路由前面。兜底路由还没挂（应用启动当中）时不用动。"""
    all_routes = app.router.routes
    at = next((i for i, r in enumerate(all_routes) if getattr(r, "path", None) == FALLBACK_PATH), None)
    if at is None or not routes:
        return
    moving = {id(r) for r in routes}
    kept = [r for r in all_routes if id(r) not in moving]
    at = next(i for i, r in enumerate(kept) if getattr(r, "path", None) == FALLBACK_PATH)
    all_routes[:] = kept[:at] + list(routes) + kept[at:]


def _load(state: ModuleState, deps: Deps) -> None:
    target = state.package + ".api"
    try:
        mod = importlib.import_module(target)
    except ModuleNotFoundError as exc:
        if exc.name in (target, state.package):                 # 还没做，不算故障
            return
        state.present, state.error = True, f"缺少依赖：{exc.name}"
        log.exception("模块 %s 导入失败", state.id)
        return
    except Exception as exc:                                    # noqa: BLE001
        state.present, state.error = True, f"导入出错：{type(exc).__name__}: {exc}"[:300]
        log.exception("模块 %s 导入失败", state.id)
        return
    state.present = True
    register = getattr(mod, "register", None)
    if not callable(register):
        state.error = "api.py 里没有 register(deps)"
        return
    before = {id(r) for r in deps.app.router.routes}
    try:
        result = register(deps) or {}
        state.routes = [r for r in deps.app.router.routes if id(r) not in before]
        state.features = [str(f) for f in result.get("features", [])]
        state.tools = [dict(t) for t in result.get("tools", [])]
        state.close = result.get("close")
        state.ok = True
    except Exception as exc:                                    # noqa: BLE001
        state.routes = [r for r in deps.app.router.routes if id(r) not in before]
        state.error = f"启动出错：{type(exc).__name__}: {exc}"[:300]
        log.exception("模块 %s 启动失败", state.id)


def register_all(deps: Deps, modules: list[tuple[str, str, str]] | None = None) -> Registry:
    """把 `MODULES` 里的模块逐个装上，再挂 `GET /api/modules`。要在应用的"接口不存在"兜底路由之前调用。"""
    states = [ModuleState(mid, name, package) for mid, name, package in (MODULES if modules is None else modules)]
    registry = Registry(states)
    deps.registry = registry
    for state in list(states):      # 复制一份再遍历：模块在 register() 里调 registry.add 会往这张表里追加，别再装第二遍
        _load(state, deps)

    @deps.app.get("/api/modules")
    def modules_view():
        return {"modules": registry.public(), "jobs": deps.scheduler.jobs()}

    def _shutdown() -> None:
        deps.scheduler.stop()
        registry.close()

    _on_shutdown(deps.app, _shutdown)
    if deps.live:
        deps.scheduler.start()
    return registry


def _on_shutdown(app: Any, fn: Callable[[], Any]) -> None:
    """应用关闭时调用 fn：把应用的 lifespan 包一层，退出时调。

    以前是往 `app.router.on_shutdown` 那张表里加。2026-12-09 核对过它其实管用（FastAPI 自己的 APIRouter 还留着这张表，
    fastapi 0.165 / starlette 1.10 和旧依赖组合的 0.125 / 0.50 上，真实的应用用 TestClient、用 uvicorn 起停，收尾都被调到）；
    但 Starlette 1.x 自己的 Router 已经没有这张表了，哪天 FastAPI 也去掉，或者有人给 `FastAPI()` 传了 `lifespan=`，
    它就悄悄不管用：关服务时定时任务不停、各模块的 `close` 不跑，而且没有任何报错。lifespan 是新旧两边都认的正式接口，
    包它不受这两件事影响；`tests/test_registry.py` 拿真实的应用核对关闭时 `close` 被调到。"""
    router = app.router
    inner = getattr(router, "lifespan_context", None)
    if not callable(inner):
        log.error("这个版本的框架上挂不了关闭时的收尾：关服务时定时任务不会停、各模块的 close 不会跑")
        return

    @contextlib.asynccontextmanager
    async def lifespan(scope_app: Any):
        async with inner(scope_app) as state:
            try:
                yield state
            finally:
                try:
                    fn()
                except Exception:                                   # noqa: BLE001
                    log.exception("关闭时的收尾出错")

    router.lifespan_context = lifespan
