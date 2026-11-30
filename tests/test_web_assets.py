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
