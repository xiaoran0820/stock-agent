"""新闻正文读取：只允许白名单站点，跳转的每一跳都要重新过白名单。不访问网络。"""

import pytest

from stockagent.data import news
from stockagent.data.http import DataError

ARTICLE = """<html><head><title>公司发布三季报_财经频道_东方财富网</title></head><body>
<div class="txtinfos" id="ContentBody"><p>公司前三季度营收同比增长 12%。</p>
<p>净利润同比增长 8%。</p><script>track()</script><p>郑重声明：本文不构成建议。</p></div>
<div class="zwothers">其他</div></body></html>"""


class _Resp:
    def __init__(self, status=200, text="", location=None):
        self.status_code = status
        self.text = text
        self.encoding = "utf-8"
        self.apparent_encoding = "utf-8"
        self.headers = {"Location": location} if location else {}


@pytest.fixture
def web(monkeypatch):
    """用一张 {网址: 响应} 的表代替网络；记录实际请求过的网址。"""
    pages, seen = {}, []

    def fake_get(url, **kwargs):
        seen.append(url)
        assert kwargs.get("allow_redirects") is False, "正文读取不能让 HTTP 库自动跟随跳转"
        return pages[url]

    monkeypatch.setattr(news.http, "get", fake_get)
    return pages, seen


def test_reads_article_body_and_drops_boilerplate(web):
    pages, seen = web
    pages["https://finance.eastmoney.com/a/1.html"] = _Resp(text=ARTICLE)
    art = news.read_article("http://finance.eastmoney.com/a/1.html?from=list")
    assert art["title"] == "公司发布三季报"
    assert art["text"] == "公司前三季度营收同比增长 12%。\n净利润同比增长 8%。"
    assert seen == ["https://finance.eastmoney.com/a/1.html"]      # 升级为 https，丢掉查询串


@pytest.mark.parametrize("url", [
    "https://example.com/a/1.html",
    "https://finance.eastmoney.com.evil.example/a/1.html",
    "https://evil.example/finance.eastmoney.com/a/1.html",
    "http://127.0.0.1:8000/api/status",
    "file:///etc/passwd",
    "ftp://finance.eastmoney.com/a/1.html",
])
def test_rejects_urls_outside_the_allowlist_without_fetching(web, url):
    _, seen = web
    with pytest.raises(DataError):
        news.read_article(url)
    assert seen == []


def test_follows_redirect_within_the_allowlist(web):
    pages, seen = web
    pages["https://finance.eastmoney.com/a/1.html"] = _Resp(302, location="//wap.eastmoney.com/a/1.html")
    pages["https://wap.eastmoney.com/a/1.html"] = _Resp(text=ARTICLE)
    assert news.read_article("https://finance.eastmoney.com/a/1.html")["title"] == "公司发布三季报"
    assert seen == ["https://finance.eastmoney.com/a/1.html", "https://wap.eastmoney.com/a/1.html"]


@pytest.mark.parametrize("location", [
    "http://127.0.0.1:8000/api/conversations",
    "http://192.168.1.1/",
    "https://evil.example/steal",
    "file:///etc/passwd",
])
def test_refuses_redirect_that_leaves_the_allowlist(web, location):
    pages, seen = web
    pages["https://finance.eastmoney.com/a/1.html"] = _Resp(302, location=location)
    with pytest.raises(DataError, match="允许范围之外"):
        news.read_article("https://finance.eastmoney.com/a/1.html")
    assert seen == ["https://finance.eastmoney.com/a/1.html"]      # 没有向跳转目标发出请求


def test_gives_up_on_redirect_loops(web):
    pages, seen = web
    pages["https://finance.eastmoney.com/a/1.html"] = _Resp(301, location="/a/2.html")
    pages["https://finance.eastmoney.com/a/2.html"] = _Resp(301, location="/a/1.html")
    with pytest.raises(DataError, match="次数过多"):
        news.read_article("https://finance.eastmoney.com/a/1.html")
    assert len(seen) == 4
