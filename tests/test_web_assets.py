"""页面引用的文件都在。第三方库目录在搬动项目时被漏掉过一次（页面打开后没有图表），这里防止再发生而不自知。"""

import stockagent.__main__ as entry
from stockagent.config import WEB_DIR


def test_every_file_the_page_references_exists():
    assert entry.missing_web_files() == []


def test_third_party_libraries_are_present_with_their_licenses():
    present = {p.name for p in (WEB_DIR / "third_party").iterdir()}
    assert {"lightweight-charts.standalone.production.js", "marked.umd.js", "purify.min.js",
            "LICENSES.txt", "lightweight-charts.LICENSE"} <= present


def test_missing_files_are_reported(tmp_path, monkeypatch):
    (tmp_path / "css").mkdir()
    (tmp_path / "css" / "app.css").write_text("", encoding="utf-8")
    (tmp_path / "index.html").write_text(
        '<link rel="stylesheet" href="/css/app.css"><script src="/third_party/gone.js"></script>'
        '<a href="https://example.com/">外部链接不检查</a><a href="#/market">页内链接不检查</a>', encoding="utf-8")
    monkeypatch.setattr(entry, "WEB_DIR", tmp_path)
    assert entry.missing_web_files() == ["third_party/gone.js"]


def test_refuses_to_start_when_page_files_are_missing(tmp_path, monkeypatch, capsys):
    (tmp_path / "index.html").write_text('<script src="/third_party/gone.js"></script>', encoding="utf-8")
    monkeypatch.setattr(entry, "WEB_DIR", tmp_path)
    assert entry.main() == 2
    assert "third_party/gone.js" in capsys.readouterr().err


# 页面脚本之间用 ES 模块互相引用（import … from "./x.js"）。index.html 只引用 main.js，上面的检查看不到它们：
# 漏了一个文件，整个页面就是一片空白。这里把每个脚本里的相对引用都找出来，核对文件在不在。
import re  # noqa: E402

_IMPORT = re.compile(r"""(?:^|[;\s])(?:import|export)\s[^;'"]*?\bfrom\s*["'](\.{1,2}/[^"']+)["']"""
                     r"""|(?:^|[;\s])import\s*["'](\.{1,2}/[^"']+)["']"""
                     r"""|\bimport\(\s*["'](\.{1,2}/[^"']+)["']\s*\)""", re.MULTILINE)


def _module_imports(path):
    text = path.read_text(encoding="utf-8")
    return [next(g for g in m.groups() if g) for m in _IMPORT.finditer(text)]


def test_every_module_the_scripts_import_exists():
    scripts = sorted((WEB_DIR / "js").rglob("*.js"))
    assert scripts, "没有找到页面脚本"
    missing = []
    for script in scripts:
        for spec in _module_imports(script):
            target = (script.parent / spec).resolve()
            if not target.is_file():
                missing.append(f"{script.relative_to(WEB_DIR)} → {spec}")
    assert missing == []


def test_module_import_check_sees_imports(tmp_path):
    """上面那条检查本身要能认出各种写法，不然它永远通过。"""
    js = tmp_path / "a.js"
    js.write_text('import { x } from "./b.js";\nimport {\n  y,\n  z,\n} from "../c.js";\n'
                  'export { w } from "./d.js";\nimport "./e.js";\nconst m = await import("./f.js");\n'
                  '// 字符串里的 "from" 和外部地址不算：\nconst s = "taken from ./g.js";\nimport u from "https://x.example/h.js";\n',
                  encoding="utf-8")
    assert _module_imports(js) == ["./b.js", "../c.js", "./d.js", "./e.js", "./f.js"]
