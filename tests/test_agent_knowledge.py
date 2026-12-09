"""助手第 7 项：知识库——用户自己的笔记和文档，存在本机，按关键词（BM25）查、按行读。

核对的是：切词、打分、切段和行号；文件夹和文档的增删改、上限，改了以后索引跟着变、删了不留残渣；
助手用工具查和读，只在用户允许的文件夹里存和删（工具直接拒绝，不靠提示词），改动能按轮撤销；
关着的文件夹助手查不到；页面的接口（粘贴、上传文本文件、二进制文件不收）。
"""

from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest

from stockagent.server.agent import inputs as inputs_mod
from stockagent.server.agent import knowledge as kb_mod
from stockagent.server.agent.knowledge import DATA_NOTE, READ_TOOLS, WRITE_TOOLS, KnowledgeError, split_chunks
from stockagent.server.agent.service import HIDDEN_REFUSED
from stockagent.server.agent.textsearch import query_terms, rank, snippet, terms

from .test_agent_memory import no_recommending, tools_called
from .test_agent_permissions import CSRF, client, kinds, llm, one  # noqa: F401

REPORT = "\n".join([
    "贵州茅台 2026 年三季报摘要",
    "营收 1200 亿元，同比增长 15%。",
    "毛利率 91.5%，比上年同期高 0.3 个百分点。",
    "经营现金流 600 亿元，和净利润没有背离。",
    "直销占比继续提高。",
])
ALL_TOOLS = READ_TOOLS | WRITE_TOOLS


def table_rows(one, table: str) -> int:
    return one.svc.db.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


# ------------------------------------------------------------------ 切词和打分 ----

def test_words_are_cut_and_scored():
    assert terms("贵州茅台 600519.SH ＡＢＣ，买") == ["贵州", "州茅", "茅台", "600519", "sh", "abc", "买"]
    assert query_terms("茅台 茅台 估值") == ["茅台", "估值"]
    assert len(query_terms(" ".join(f"w{i}" for i in range(100)))) == 64
    texts = ["茅台的估值和分红", "银行股的估值", "今天天气不错", "茅台 茅台 茅台 直销"]
    assert [i for i, _ in rank("茅台 估值", texts)] == [0, 3, 1]       # 两个词都有的在前；一个都没有的不出现
    assert rank("", texts) == [] and rank("茅台", []) == []
    assert rank("茅", ["贵州茅台"]) == []                               # 单独一个汉字查不到（只记了两个字的片段）
    assert sorted(i for i, _ in rank("毛利率", ["净利率提高", "毛利下降"])) == [0, 1]   # 按两个字的片段对：部分对上也算
    text = "开头" + "很长的铺垫" * 40 + "这里讲毛利率的变化" + "后面" * 50
    cut = snippet(text, "毛利率", 60)
    assert "毛利率" in cut and cut.startswith("…") and cut.endswith("…") and len(cut) == 62
    assert snippet("没有关键词的一段", "毛利率", 4) == "没有关键…"


def test_documents_are_cut_into_chunks_that_remember_their_lines():
    assert split_chunks("第一段第一行\n第一段第二行\n\n第二段") == [(1, 4, "第一段第一行\n第一段第二行\n\n第二段")]
    assert [(a, b) for a, b, _ in split_chunks("\n".join(["字" * 300] * 6))] == [(1, 2), (3, 4), (5, 6)]
    long = split_chunks("开头\n" + "长" * 2000 + "\n结尾")                 # 超长的一行按字切，行号相同
    assert [(a, b, len(t)) for a, b, t in long] == [(1, 1, 2), (2, 2, 800), (2, 2, 800), (2, 2, 400), (3, 3, 2)]
    paragraphs = "\n".join(["句" * 100] * 5 + [""] + ["话" * 100] * 5)    # 攒到一半以上，遇到空行就切
    assert [(a, b) for a, b, _ in split_chunks(paragraphs)] == [(1, 5), (7, 11)]
    assert split_chunks("\n\n标题\n\n") == [(3, 3, "标题")] and split_chunks("\n \n") == []


# ------------------------------------------------------------------ 文件夹和文档 ----

def test_collections_and_documents(one, monkeypatch):
    kb = one.svc.knowledge
    assert kb.collections() == []
    notes = kb.default_collection()
    assert (notes["name"], notes["writable"], notes["enabled"]) == ("我的笔记", False, True)
    assert kb.default_collection()["id"] == notes["id"] and len(kb.collections()) == 1
    reports = kb.create_collection("研报", "  券商研报的  摘要 ")
    assert reports["note"] == "券商研报的 摘要"
    for args, why in [(("",), "不能为空"), (("研报",), "已经有"), (("x" * 41,), "最长"), (("新的", "说" * 201), "最多")]:
        with pytest.raises(KnowledgeError, match=why):
            kb.create_collection(*args)
    with pytest.raises(KnowledgeError, match="已经有"):
        kb.update_collection(reports["id"], name="我的笔记")
    assert kb.update_collection("研报", note="券商研报的摘要")["note"] == "券商研报的摘要"     # 名字也认
    with pytest.raises(KnowledgeError, match="没有这个文件夹"):
        kb.update_collection("没有的", note="x")

    doc = kb.add_doc(reports["id"], "茅台三季报", REPORT)
    assert (doc["chars"], doc["lines"], doc["source"], doc["collection"]) == (len(REPORT), 5, "paste", "研报")
    loose = kb.add_doc(None, "随手记", "复盘：今天成交额放大")                  # 没说放哪：放进「我的笔记」
    assert loose["collection_id"] == notes["id"]
    for args, kwargs, why in [((reports["id"], "", "x"), {}, "标题"), ((reports["id"], "t", " \n "), {}, "没有内容"),
                              (("没有的", "t", "x"), {}, "没有这个文件夹"),
                              ((reports["id"], "t", "字" * 11), {"limit": 10}, "文档太长：11 字")]:
        with pytest.raises(KnowledgeError, match=why):
            kb.add_doc(*args, **kwargs)

    [hit] = kb.search("毛利率")
    assert (hit["doc_id"], hit["title"], hit["collection"], hit["lines"]) == (doc["id"], "茅台三季报", "研报", "1-5")
    assert "毛利率 91.5%" in hit["snippet"]
    assert kb.search("三季报")[0]["doc_id"] == doc["id"]                       # 标题也查
    assert kb.search("毛利率", collection="我的笔记") == [] and kb.search("  ") == []
    many = kb.add_doc(notes["id"], "估值笔记", "\n\n".join(f"第 {i} 段讲估值。" + "字" * 500 for i in range(6)))
    assert [r["lines"] for r in kb.search("估值")] == ["1-1", "3-3", "5-5"]    # 一份文档最多出三段
    kb.delete_doc(many["id"])

    part = kb.read(doc["id"], 2, 2)
    assert part["text"] == "2: 营收 1200 亿元，同比增长 15%。\n3: 毛利率 91.5%，比上年同期高 0.3 个百分点。"
    assert (part["start_line"], part["end_line"], part["total_lines"], part["more"]) == (2, 3, 5, True)
    assert kb.read(doc["id"], 4, 999)["end_line"] == 5 and kb.read(doc["id"], 4)["more"] is False
    for args, why in [((6,), "只有 5 行"), (("第二行",), "整数")]:
        with pytest.raises(KnowledgeError, match=why):
            kb.read(doc["id"], *args)
    wide = kb.add_doc(notes["id"], "长行", "\n".join("宽" * 790 for _ in range(30)))
    capped = kb.read(wide["id"])                                              # 一次最多 1.5 万字
    assert capped["end_line"] == 18 and capped["more"] is True
    kb.delete_doc(wide["id"])

    kb.update_collection(reports["id"], enabled=False)                         # 关着的：助手查不到、读不到
    assert kb.search("毛利率") == [] and kb.search("毛利率", only_enabled=False)[0]["doc_id"] == doc["id"]
    with pytest.raises(KnowledgeError, match="关掉了"):
        kb.read(doc["id"])
    assert kb.read(doc["id"], only_enabled=False)["total_lines"] == 5
    kb.update_collection(reports["id"], enabled=True)

    kb.update_doc(doc["id"], text=REPORT.replace("毛利率", "净资产"), title="茅台 2026 三季报")
    assert kb.search("毛利率") == [] and kb.search("净资产")[0]["title"] == "茅台 2026 三季报"   # 改了就重建索引
    kb.update_doc(doc["id"], collection="我的笔记")
    assert kb.doc(doc["id"])["collection"] == "我的笔记"
    assert kb.delete_doc(doc["id"]) and not kb.delete_doc(doc["id"])
    assert kb.delete_collection("研报") == 0 and kb.delete_collection(notes["id"]) == 1
    assert kb.collections() == [] and kb.docs() == []
    assert (table_rows(one, "kb_docs"), table_rows(one, "kb_chunks"), table_rows(one, "kb_terms")) == (0, 0, 0)


def test_limits(one, monkeypatch):
    kb = one.svc.knowledge
    monkeypatch.setattr(kb_mod, "MAX_COLLECTIONS", 2)
    kb.create_collection("一")
    kb.create_collection("二")
    with pytest.raises(KnowledgeError, match="最多 2 个文件夹"):
        kb.create_collection("三")
    monkeypatch.setattr(kb_mod, "MAX_TOTAL_CHARS", 50_000)
    first = kb.add_doc("一", "甲", "甲" * 30_000)
    with pytest.raises(KnowledgeError, match="合计最多 5 万字，加上这份是 6 万字"):
        kb.add_doc("一", "乙", "乙" * 30_000)
    kb.update_doc(first["id"], text="甲" * 40_000)                             # 改写自己不算两份
    monkeypatch.setattr(kb_mod, "MAX_DOCS", 2)
    kb.add_doc("二", "丙", "丙")
    with pytest.raises(KnowledgeError, match="最多 2 份文档"):
        kb.add_doc("二", "丁", "丁")


# ------------------------------------------------------------------ 助手 ----

def test_the_assistant_searches_and_reads_by_line(one):
    kb = one.svc.knowledge
    cid = one.new()
    one.say(cid, "PLAIN 你好")
    assert not ALL_TOOLS & set(one.offered(-1)) and "## 知识库" not in one.system(-1)
    refused = one.svc.run_tool(SimpleNamespace(conversation={"id": cid}), "t1", "knowledge_search", {"query": "x"})
    assert refused.is_error and refused.data["error"] == HIDDEN_REFUSED                # 没给的工具硬调也不执行

    reports = kb.create_collection("研报", "券商研报的摘要")
    doc = kb.add_doc(reports["id"], "茅台三季报", REPORT)
    one.say(cid, 'CALL knowledge_search {"query": "毛利率"}')
    assert READ_TOOLS <= set(one.offered(-1)) and not WRITE_TOOLS & set(one.offered(-1))  # 没有能存的文件夹
    system = one.system(-1)
    assert "- 研报（1 份；用途：券商研报的摘要；助手只能读）" in system and DATA_NOTE in system
    assert doc["id"] in one.sent(-1) and "1-5" in one.sent(-1) and DATA_NOTE in one.sent(-1)
    one.say(cid, f'CALL knowledge_read {{"doc_id": "{doc["id"]}", "start_line": 3, "max_lines": 1}}')
    assert "3: 毛利率 91.5%" in one.sent(-1) and "2: 营收" not in one.sent(-1)
    _, messages = one.say(cid, 'CALL knowledge_read {"doc_id": "nope"}')
    assert "没有这份文档" in tools_called(messages, "knowledge_read")[-1]["error"]

    kb.update_collection(reports["id"], enabled=False)
    one.say(cid, "PLAIN 再来")
    assert not ALL_TOOLS & set(one.offered(-1)) and "## 知识库" not in one.system(-1)


def test_the_assistant_writes_only_where_the_user_allows(one, monkeypatch):
    kb = one.svc.knowledge
    reports = kb.create_collection("研报", "券商研报的摘要")
    theirs = kb.add_doc(reports["id"], "茅台三季报", REPORT)
    mine = kb.create_collection("助手整理", "助手整理好的复盘", writable=True)
    cid = one.new()
    made, messages = one.say(cid, 'CALL knowledge_save {"collection": "助手整理", "title": "12-09 复盘", '
                                  '"text": "成交额放大\\n北向资金流入"}')
    assert "approval" not in kinds(messages) and ALL_TOOLS <= set(one.offered(-1))
    assert "- 助手整理（0 份；用途：助手整理好的复盘；助手能往里存（knowledge_save））" in one.system(0)
    [saved] = kb.docs("助手整理")
    assert (saved["title"], saved["source"], saved["lines"]) == ("12-09 复盘", "assistant", 2)
    assert kb.search("北向资金")[0]["doc_id"] == saved["id"]
    assert one.svc.undo(cid, str(made))["undone"] == 1 and kb.docs("助手整理") == [] and kb.search("北向资金") == []
    assert one.svc.redo(cid, str(made))["redone"] == 1
    assert [d["id"] for d in kb.docs("助手整理")] == [saved["id"]] and kb.search("北向资金")

    edit, _ = one.say(cid, f'CALL knowledge_save {{"doc_id": "{saved["id"]}", "text": "改写：成交额缩小"}}')
    assert kb.doc(saved["id"])["text"] == "改写：成交额缩小" and kb.search("北向资金") == []
    one.svc.undo(cid, str(edit))
    assert kb.doc(saved["id"])["text"] == "成交额放大\n北向资金流入" and kb.search("北向资金")

    monkeypatch.setattr(kb_mod, "MAX_SAVE_CHARS", 10)
    for call, why in [(f'{{"doc_id": "{theirs["id"]}", "text": "x"}}', "只让助手读"),
                      ('{"collection": "研报", "title": "t", "text": "x"}', "只让助手读"),
                      ('{"collection": "没有的", "title": "t", "text": "x"}', "能存的有：「助手整理」"),
                      ('{"collection": "助手整理", "title": "t", "text": "' + "字" * 11 + '"}', "上限 10 字")]:
        _, messages = one.say(cid, "CALL knowledge_save " + call)
        assert why in tools_called(messages, "knowledge_save")[-1]["error"]
    assert kb.doc(theirs["id"])["text"] == REPORT and len(kb.docs()) == 2

    gone, messages = one.say(cid, f'CALL knowledge_delete {{"doc_id": "{saved["id"]}"}}')   # 这段对话自己存的：不问
    assert "approval" not in kinds(messages) and kb.docs("助手整理") == [] and kb.search("北向资金") == []
    one.svc.undo(cid, str(gone))
    assert kb.doc(saved["id"])["title"] == "12-09 复盘" and kb.search("北向资金")
    one.send(cid, f'CALL knowledge_delete {{"doc_id": "{theirs["id"]}"}}')                   # 用户的：先问
    one.svc.approvals.decide(one.waiting(cid)["id"], "allow")
    messages = one.idle(cid)
    assert "只让助手读" in tools_called(messages, "knowledge_delete")[-1]["error"] and kb.doc(theirs["id"])

    kb.update_collection(mine["id"], writable=False)
    one.say(cid, "PLAIN 好")
    assert READ_TOOLS <= set(one.offered(-1)) and not WRITE_TOOLS & set(one.offered(-1))


def test_undo_does_not_put_documents_back_into_a_deleted_folder(one):
    kb = one.svc.knowledge
    mine = kb.create_collection("助手整理", writable=True)
    cid = one.new()
    one.say(cid, 'CALL knowledge_save {"collection": "助手整理", "title": "复盘", "text": "成交额放大"}')
    gone, _ = one.say(cid, f'CALL knowledge_delete {{"doc_id": "{kb.docs()[0]["id"]}"}}')
    kb.delete_collection(mine["id"])
    undone = one.svc.undo(cid, str(gone))
    assert undone["undone"] == 0 and "「复盘」原来所在的文件夹已经删了" in undone["failed"][0]["error"]
    assert kb.docs() == [] and table_rows(one, "kb_chunks") == 0 and table_rows(one, "kb_terms") == 0
    said = inputs_mod.run_command(one.svc, cid, "undo", "")            # 用 /undo 撤：也写清几处没撤成、为什么
    assert said["message"] == "撤销了 0 处改动，1 处没撤成：" + undone["failed"][0]["error"]


def test_the_words_people_see_do_not_recommend_stocks(one):
    kb = one.svc.knowledge
    kb.create_collection("研报", "券商研报的摘要")
    kb.create_collection("助手整理", "", writable=True)
    kb.add_doc("研报", "茅台三季报", REPORT)
    no_recommending(kb.prompt_part(None) + DATA_NOTE)


# ------------------------------------------------------------------ 接口 ----

def test_http_routes(client):
    assert client.post("/api/agent/knowledge/collections", json={"name": "研报"}).status_code == 403
    made = client.post("/api/agent/knowledge/collections", json={"name": "研报", "note": "券商研报"}, headers=CSRF)
    assert made.status_code == 200 and made.json()["writable"] is False
    coll = made.json()["id"]
    again = client.post("/api/agent/knowledge/collections", json={"name": "研报"}, headers=CSRF)
    assert again.status_code == 400 and "已经有" in again.json()["error"]
    patched = client.patch(f"/api/agent/knowledge/collections/{coll}", json={"writable": True}, headers=CSRF)
    assert patched.json()["writable"] is True
    assert client.patch("/api/agent/knowledge/collections/nope", json={"writable": True},
                        headers=CSRF).status_code == 404

    pasted = client.post("/api/agent/knowledge/docs", json={"collection_id": coll, "title": "茅台三季报",
                                                            "text": REPORT}, headers=CSRF)
    assert pasted.status_code == 200 and pasted.json()["source"] == "paste"
    data = base64.b64encode("北向资金\r\n流入".encode("gb18030")).decode()       # 不是 UTF-8 的按 GB18030 解
    up = client.post("/api/agent/knowledge/docs", json={"collection_id": coll, "name": "笔记/复盘.md", "data": data},
                     headers=CSRF)
    assert up.status_code == 200 and (up.json()["title"], up.json()["source"]) == ("复盘.md", "file")
    assert client.get(f"/api/agent/knowledge/docs/{up.json()['id']}").json()["text"] == "北向资金\n流入"
    for data, why in [(base64.b64encode(b"%PDF-1.7\x00\x01").decode(), "PDF、Word 请先转成文字"),
                      ("不是base64", "base64")]:
        bad = client.post("/api/agent/knowledge/docs", json={"name": "x.pdf", "data": data}, headers=CSRF)
        assert bad.status_code == 400 and why in bad.json()["error"]
    assert client.post("/api/agent/knowledge/docs", json={"collection_id": "nope", "title": "t", "text": "x"},
                       headers=CSRF).status_code == 404

    listed = client.get("/api/agent/knowledge").json()
    assert [(c["name"], c["docs"]) for c in listed["collections"]] == [("研报", 2)]
    assert listed["limits"]["doc_chars"] == kb_mod.MAX_DOC_CHARS
    titles = [d["title"] for d in client.get("/api/agent/knowledge/docs", params={"collection_id": coll}).json()["docs"]]
    assert titles == ["复盘.md", "茅台三季报"]
    client.patch(f"/api/agent/knowledge/collections/{coll}", json={"enabled": False}, headers=CSRF)
    found = client.get("/api/agent/knowledge/search", params={"q": "毛利率"}).json()["results"]
    assert [r["title"] for r in found] == ["茅台三季报"]                          # 页面上关着的也查得到
    assert client.app.state.agent.knowledge.search("毛利率") == []               # 助手查不到

    doc = pasted.json()["id"]
    assert client.patch(f"/api/agent/knowledge/docs/{doc}", json={"text": "改过了：净资产"},
                        headers=CSRF).json()["chars"] == 7
    assert client.get("/api/agent/knowledge/search", params={"q": "毛利率"}).json()["results"] == []
    assert client.get("/api/agent/knowledge/docs/nope").status_code == 404
    assert client.delete(f"/api/agent/knowledge/docs/{up.json()['id']}", headers=CSRF).status_code == 200
    assert client.delete(f"/api/agent/knowledge/docs/{up.json()['id']}", headers=CSRF).status_code == 404
    assert client.delete(f"/api/agent/knowledge/collections/{coll}", headers=CSRF).json() == \
        {"ok": True, "deleted_docs": 1}
    assert client.get("/api/agent/knowledge").json()["collections"] == []
