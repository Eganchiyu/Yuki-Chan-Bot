"""记忆系统单元测试：RAG 召回打分、Chroma 快查、跨轮召回缓存 (RecallCacheStore) 与小本本 (NotebookStore)。"""
import datetime

import chromadb

from config import cfg
from core import session_pipeline as sp_mod
from core.maid import maid_tools
from core.notebook import NOTEBOOK_MAX_CHARS, NotebookStore
from core.recall_cache import RecallCacheStore
from core.session_pipeline import SessionPipeline
from modules.memory.rag import RECENCY_FLOOR, MemoryRAG


class _FakeModel:
    def encode(self, text):
        return type("V", (), {"tolist": lambda self: [0.1, 0.2, 0.3]})()


class _FakeCollection:
    def __init__(self, docs):
        self.docs = docs

    def count(self):
        return len(self.docs)

    def query(self, query_embeddings=None, n_results=8, where=None):
        ranked = sorted(self.docs, key=lambda d: d[3])[:n_results]
        return {
            "ids": [[d[0] for d in ranked]],
            "documents": [[d[1] for d in ranked]],
            "metadatas": [[d[2] for d in ranked]],
            "distances": [[d[3] for d in ranked]],
        }

    def get(self, where_document=None, where=None, include=None, limit=None):
        hit = [d for d in self.docs if self._match(d[1], where_document)]
        return {
            "ids": [d[0] for d in hit],
            "documents": [d[1] for d in hit],
            "metadatas": [d[2] for d in hit],
        }

    @staticmethod
    def _match(content, where_document):
        if not where_document:
            return True
        if "$and" in where_document:
            return all(_FakeCollection._match(content, c) for c in where_document["$and"])
        if "$or" in where_document:
            return any(_FakeCollection._match(content, c) for c in where_document["$or"])
        return where_document.get("$contains", "") in content


def _make_rag(docs):
    rag = object.__new__(MemoryRAG)
    rag.collection = _FakeCollection(docs)
    rag.model = _FakeModel()
    rag.name_blacklist = []
    return rag


# ==================== RAG 召回打分与重排 ====================

def test_rag_scoring_boosts_and_decay():
    """纯语义分 relevance 不被加权污染；同群/发言者相对加成不反超高相关跨群记忆；时间衰减偏好近期。"""
    local_item = MemoryRAG._calculate_final_item(
        "Alice 和 Yuki 在本群聊讨论浏览器模式",
        {"chat_id": "10001"},
        0.2,
        [("浏览器", 0.8)],
        chat_id="10001",
        speaker_names=["Alice"],
    )
    other_item = MemoryRAG._calculate_final_item(
        "另一个群聊也讨论浏览器模式",
        {"chat_id": "20002"},
        0.9,
        [],
        chat_id="10001",
        speaker_names=["Alice"],
    )
    assert local_item["relevance"] == 0.2 and other_item["relevance"] == 0.9
    assert local_item["score"] > local_item["relevance"]
    assert other_item["score"] > local_item["score"]

    now = datetime.datetime(2026, 10, 25, 12, 0).timestamp()
    recent = MemoryRAG._calculate_final_item("【日记(2026-10-24 10:00)】：同一件事", {}, 0.6, [], now=now)
    old = MemoryRAG._calculate_final_item("【日记(2024-01-01 10:00)】：同一件事", {}, 0.6, [], now=now)
    undated = MemoryRAG._calculate_final_item("没有日期前缀的日记", {}, 0.6, [], now=now)
    meta_ts = MemoryRAG._calculate_final_item(
        "无日期前缀", {"timestamp": datetime.datetime(2025, 1, 1).timestamp()}, 0.6, [], now=now
    )
    assert recent["decay"] > 0.99
    assert RECENCY_FLOOR <= old["decay"] < recent["decay"]
    assert undated["decay"] == 1.0 and meta_ts["decay"] < 1.0
    assert recent["score"] > old["score"]


def test_keyword_coverage_and_search_diaries():
    """关键词覆盖度惩罚单虚词弱命中，且跨群高相关日记能正常召回。"""
    keywords = [("一起", 0.4), ("打游戏", 0.35), ("周末", 0.25)]
    assert MemoryRAG._keyword_coverage("【日记(2026-10-20)】：今天一起很累", keywords, 1.0) < (
        MemoryRAG._keyword_coverage("【日记(2026-10-20)】：周末打游戏", keywords, 1.0)
    )
    assert MemoryRAG._keyword_coverage("完全不相关", keywords, 1.0) == 0.0

    docs = [
        ("d1", "【日记(2026-10-24 10:00)】：周末和主人一起打游戏，好开心", {"chat_id": "10001"}, 0.10),
        ("d2", "【日记(2024-01-01 10:00)】：今天很累", {"chat_id": "10001"}, 0.95),
        ("d3", "【日记(2024-02-01 10:00)】：今天吃了面", {"chat_id": "10001"}, 0.96),
    ]
    results = _make_rag(docs).search_diaries("周末要不要一起打游戏", chat_id="10001", n_results=2)
    assert results and results[0]["content"].startswith("【日记(2026-10-24")
    assert all(0.0 <= r["relevance"] <= 1.0 for r in results)

    cross_docs = [
        ("d1", "【日记(2026-10-24 10:00)】：别的群聊讨论代码报错", {"chat_id": "20002"}, 0.10),
        ("d2", "【日记(2026-10-24 10:00)】：这个群聊聊了别的事", {"chat_id": "10001"}, 0.90),
    ]
    cross_res = _make_rag(cross_docs).search_diaries("代码报错", chat_id="10001", n_results=1)
    assert cross_res[0]["metadata"]["chat_id"] == "20002"


def test_search_diary_fast_uses_where_document(monkeypatch):
    """小女仆快速查日记使用 where_document 下推过滤，不走全表扫描。"""
    docs = [
        "【日记(2026-05-20 10:00)】：主人过生日",
        "【日记(2026-05-21 10:00)】：今天写代码",
        "【日记(2026-06-01 10:00)】：Nothing Special",
    ]
    collection = _FakeCollection([(f"id{i}", d, {}, 0.5) for i, d in enumerate(docs)])
    calls = []
    orig_get = collection.get

    def tracking_get(**kwargs):
        calls.append(kwargs)
        return orig_get(**kwargs)

    collection.get = tracking_get
    monkeypatch.setattr(
        chromadb,
        "PersistentClient",
        type("C", (), {"__init__": lambda self, path=None: None, "get_collection": lambda self, name: collection}),
    )

    by_date = maid_tools.search_diary_fast(date_str="2026-05")
    by_kw = maid_tools.search_diary_fast(keyword="nothing special")
    missing = maid_tools.search_diary_fast(keyword="不存在的词")

    assert "主人过生日" in by_date and "今天写代码" in by_date
    assert "Nothing Special" in by_kw
    assert "没有相关记录" in missing
    assert calls and all("where_document" in c for c in calls)


def _patch_diary_collection(monkeypatch, docs):
    """docs: [(doc, metadata), ...] 注入 search_diary_fast 使用的假 collection。"""
    entries = [(f"id{i}", d, m, 0.5) for i, (d, m) in enumerate(docs)]
    collection = _FakeCollection(entries)
    monkeypatch.setattr(
        chromadb,
        "PersistentClient",
        type("C", (), {"__init__": lambda self, path=None: None, "get_collection": lambda self, name: collection}),
    )
    return collection


def test_search_diary_fast_labels_and_soft_ratio(monkeypatch):
    """本群/别的群标注 + 软比例（本群占多数、别的群少量），本群 0 命中时说明。"""
    docs = [(f"【日记(2026-05-2{i} 10:00)】：本群聊了同一件事 {i}", {"chat_id": "10001"}) for i in range(10)]
    docs += [(f"【日记(2026-06-0{i} 10:00)】：别的群也聊了同一件事 {i}", {"chat_id": "20002"}) for i in range(10)]
    _patch_diary_collection(monkeypatch, docs)

    out = maid_tools.search_diary_fast(keyword="同一件事", chat_id="10001", chat_mode="group")
    local_lines = [l for l in out.splitlines() if "[本群] " in l]
    other_lines = [l for l in out.splitlines() if "[群:20002] " in l]
    assert len(local_lines) == maid_tools.DIARY_LOCAL_QUOTA
    assert len(other_lines) == maid_tools.DIARY_OTHER_QUOTA

    # 别的群记录很少时，名额软性让给本群
    few_other = [(f"【日记(2026-05-2{i} 10:00)】：同一件事 {i}", {"chat_id": "10001"}) for i in range(6)]
    few_other += [("【日记(2026-06-01 10:00)】：同一件事", {"chat_id": "20002"})]
    _patch_diary_collection(monkeypatch, few_other)
    out2 = maid_tools.search_diary_fast(keyword="同一件事", chat_id="10001", chat_mode="group")
    assert len([l for l in out2.splitlines() if "[本群] " in l]) == 6
    assert len([l for l in out2.splitlines() if "[群:20002] " in l]) == 1


def test_search_diary_fast_no_local_or_no_records(monkeypatch):
    """本群没有相关记录 → 只用别的群并说明；全无 → 没有相关记录。"""
    docs = [("【日记(2026-06-01 10:00)】：别的群聊了潜水", {"chat_id": "20002"})]
    _patch_diary_collection(monkeypatch, docs)
    out = maid_tools.search_diary_fast(keyword="潜水", chat_id="10001", chat_mode="group")
    assert "本群没有相关记录" in out
    assert "[群:20002] " in out

    _patch_diary_collection(monkeypatch, docs)
    empty = maid_tools.search_diary_fast(keyword="完全无关的词", chat_id="10001", chat_mode="group")
    assert empty.strip() == "没有相关记录。"


def test_search_diary_fast_no_args_samples_ids_before_fetching_docs(monkeypatch):
    """无参随机翻看时先拉 metadatas 抽样 ID，再仅按抽中的 ID 拉 documents，且复用 PersistentClient。"""
    entries = [
        (f"id{i}", f"【日记(2026-05-{i+1:02d} 10:00)】：第{i}篇日记", {"chat_id": "10001" if i < 12 else "20002"})
        for i in range(20)
    ]
    get_calls = []
    init_count = [0]

    class _TwoStageCollection:
        def get(self, where_document=None, include=None, ids=None):
            get_calls.append({"include": include, "ids": ids, "where_document": where_document})
            if include == ["metadatas"] and ids is None:
                return {
                    "ids": [e[0] for e in entries],
                    "metadatas": [e[2] for e in entries],
                    "documents": None,
                }
            if ids is not None:
                id_set = set(ids)
                hit = [e for e in entries if e[0] in id_set]
                return {
                    "ids": [e[0] for e in hit],
                    "documents": [e[1] for e in hit],
                }
            return {"ids": [], "documents": [], "metadatas": []}

    col = _TwoStageCollection()

    class _Client:
        def __init__(self, path=None):
            init_count[0] += 1

        def get_collection(self, name):
            return col

    monkeypatch.setattr(chromadb, "PersistentClient", _Client)
    out1 = maid_tools.search_diary_fast(chat_id="10001", chat_mode="group")
    out2 = maid_tools.search_diary_fast(chat_id="10001", chat_mode="group")
    assert "随机翻看日记本（共 20 条" in out1
    assert "[本群]" in out1 and "[群:20002]" in out1
    # 两次调用只初始化一次 PersistentClient
    assert init_count[0] == 1
    # 第一次调用分两步：1) include=['metadatas'], 2) ids=8个抽样ID, include=['documents']
    assert get_calls[0]["include"] == ["metadatas"] and get_calls[0]["ids"] is None
    assert get_calls[1]["include"] == ["documents"] and len(get_calls[1]["ids"]) == maid_tools.DIARY_PREVIEW_MAX


# ==================== 跨轮召回缓存 (RecallCacheStore) & 小本本 (NotebookStore) ====================

def test_recall_cache_persistence_and_pipeline_merge(tmp_path, monkeypatch):
    """RecallCacheStore 持久化最近两轮 top-1，且 SessionPipeline._merge_recent_recall 按预期去重与排序。"""
    cache_file = tmp_path / "recall_best.json"
    store = RecallCacheStore(path=str(cache_file))
    monkeypatch.setattr(sp_mod, "recall_cache_store", store)
    monkeypatch.setattr(cfg.rag, "inject_top_k", 3)

    pipeline = SessionPipeline.__new__(SessionPipeline)

    # 第 1 轮：无历史保留，直接取前 3 条，并把 top-1 (A) 存入缓存
    r1 = [{"content": "A", "score": 0.9}, {"content": "B", "score": 0.8}, {"content": "C", "score": 0.7}]
    out1 = pipeline._merge_recent_recall("chat1", r1)
    assert [x["content"] for x in out1] == ["A", "B", "C"]
    assert [x["content"] for x in store.get("chat1")] == ["A"]

    # 第 2 轮：带上一轮 top-1 (A)，新召回补齐 2 条 (D, E)，列表顺序为 新召回 + 保留条目
    r2 = [{"content": "D", "score": 0.95}, {"content": "E", "score": 0.85}, {"content": "F", "score": 0.75}]
    out2 = pipeline._merge_recent_recall("chat1", r2)
    assert [x["content"] for x in out2] == ["D", "E", "A"]

    # 重建实例验证落盘持久化：此时历史保留为 [A, D]（最多 2 条）
    reloaded = RecallCacheStore(path=str(cache_file))
    assert [x["content"] for x in reloaded.get("chat1")] == ["A", "D"]


def test_notebook_store_roundtrip_and_truncation(tmp_path):
    """NotebookStore 支持空文件默认、双区截断（日常350/路标160）以及损坏 JSON 容错。"""
    from core.notebook import NOTEBOOK_DAILY_MAX_CHARS, NOTEBOOK_PLANS_MAX_CHARS

    nb_path = tmp_path / "notebook.json"
    store = NotebookStore(path=str(nb_path))
    assert store.load() == ""

    saved = store.save("A" * (NOTEBOOK_DAILY_MAX_CHARS + 50))
    assert len(saved) == NOTEBOOK_DAILY_MAX_CHARS
    assert store.load() == "A" * NOTEBOOK_DAILY_MAX_CHARS

    plans = store.save_zone("plans", "B" * (NOTEBOOK_PLANS_MAX_CHARS + 10))
    assert len(plans) == NOTEBOOK_PLANS_MAX_CHARS
    zones = store.load_zones()
    assert zones["plans"] == "B" * NOTEBOOK_PLANS_MAX_CHARS
    assert zones["daily"] == "A" * NOTEBOOK_DAILY_MAX_CHARS
    # 整本可见文本仍不超过 512 字上限
    assert len(store.render()) <= NOTEBOOK_MAX_CHARS

    nb_path.write_text("{corrupted json", encoding="utf-8")
    assert store.load() == ""


def test_notebook_legacy_content_migrates_to_daily(tmp_path):
    """旧格式 {"content": ...} 读取时回落为日常随记区。"""
    import json as _json

    nb_path = tmp_path / "notebook.json"
    nb_path.write_text(_json.dumps({"content": "旧版随手记"}, ensure_ascii=False), encoding="utf-8")
    store = NotebookStore(path=str(nb_path))
    assert store.load_zones() == {"daily": "旧版随手记", "plans": ""}
    store.save_zone("plans", "长期目标")
    assert store.load_zones() == {"daily": "旧版随手记", "plans": "长期目标"}


def test_rag_save_memory_deduplicates_with_chat_id_under_chroma():
    """ChromaDB 真实 EphemeralClient 下，带 chat_id 的多条件 $and 24h 去重正常生效且不抛异常。"""
    client = chromadb.EphemeralClient()
    rag = object.__new__(MemoryRAG)
    rag.collection = client.get_or_create_collection(name="test_dedup_chat")
    rag.model = _FakeModel()
    rag.name_blacklist = []

    first_id = rag.save_diary("【日记(2026-11-23 12:00)】：今天在群里聊了技术债修复", chat_id="10001")
    dup_id = rag.save_diary("【日记(2026-11-23 12:00)】：今天在群里聊了技术债修复", chat_id="10001")
    other_chat_id = rag.save_diary("【日记(2026-11-23 12:00)】：今天在群里聊了技术债修复", chat_id="20002")

    assert first_id is not None
    assert dup_id is None
    assert other_chat_id is not None
    assert rag.collection.count() == 2


# ==================== 群黑话 (Jargon) 与情境表达习惯 (StyleHabit) ====================

async def test_jargon_store_thresholds_inference_and_matching(tmp_path):
    """群黑话频次阶梯阈值、三步防幻觉推断（真黑话 vs 普通白话）及纯 user 提取匹配。"""
    import json
    from unittest.mock import AsyncMock, patch

    from modules.memory.jargon_matcher import format_jargon_reference, match_jargons_for_text
    from modules.memory.jargon_miner import (
        extract_candidates_from_dialogue,
        infer_jargon_meaning,
        should_infer_jargon,
    )
    from modules.memory.jargon_store import JargonStore

    store = JargonStore(str(tmp_path / "jargon.db"))
    try:
        for i in range(3):
            recs = store.record_candidates("10001", [("典中典", f"证据{i}")])
            assert len(recs) == 1 and recs[0].count == i + 1
            assert should_infer_jargon(recs[0]) is False

        recs = store.record_candidates("10001", [("典中典", "证据3")])
        assert recs[0].count == 4 and should_infer_jargon(recs[0]) is True

        for i in range(4):
            store.record_candidates("10001", [("坐牢", f"今天加班写bug真是坐牢 {i}")])
        rec = [r for r in store.list_jargons() if r.content == "坐牢"][0]
        responses_jargon = [
            json.dumps({"meaning": "指在工作或游戏中陷入枯燥痛苦的困境", "no_info": False}, ensure_ascii=False),
            json.dumps({"meaning": "被关进监狱服刑"}, ensure_ascii=False),
            json.dumps({"is_similar": False, "reason": "群里指加班痛苦，与监狱字面义不同"}, ensure_ascii=False),
        ]
        with patch("modules.memory.jargon_miner._call_fast_llm", new_callable=AsyncMock, side_effect=responses_jargon):
            assert await infer_jargon_meaning(rec, store=store) is True
        verified = store.load_verified_jargons("10001")
        assert len(verified) == 1 and verified[0].content == "坐牢"

        for i in range(4):
            store.record_candidates("10001", [("电脑", f"买了个新电脑 {i}")])
        plain_rec = [r for r in store.list_jargons() if r.content == "电脑"][0]
        responses_plain = [
            json.dumps({"meaning": "电子计算机设备", "no_info": False}, ensure_ascii=False),
            json.dumps({"meaning": "电子计算机"}, ensure_ascii=False),
            json.dumps({"is_similar": True, "reason": "完全相同的常见词汇"}, ensure_ascii=False),
        ]
        with patch("modules.memory.jargon_miner._call_fast_llm", new_callable=AsyncMock, side_effect=responses_plain):
            assert await infer_jargon_meaning(plain_rec, store=store) is False
        assert all(r.content != "电脑" for r in store.load_verified_jargons("10001"))

        dialogue = [
            {"role": "user", "content": "群友A: 今天又爆典了"},
            {"role": "assistant", "content": "哈哈确实"},
            {"role": "user", "content": "群友B: 真的太爆典了"},
            {"role": "user", "content": "群友C: 每日爆典任务完成"},
        ]
        extract_resp = json.dumps([{"content": "爆典", "idx": 0}], ensure_ascii=False)
        with patch("modules.memory.jargon_miner._call_fast_llm", new_callable=AsyncMock, return_value=extract_resp):
            extracted = await extract_candidates_from_dialogue("20002", dialogue, store=store)
        assert len(extracted) == 1 and extracted[0].content == "爆典"

        store.update_inference_result("爆典", is_jargon=True, meaning="指某人说出极具代表性的逆天/经典言论", last_inference_count=4)
        matches = match_jargons_for_text("20002", "今天群里怎么又在爆典啊", store=store)
        assert matches == [("爆典", "指某人说出极具代表性的逆天/经典言论")]
        hint = format_jargon_reference(matches)
        assert "爆典" in hint and "群聊黑话/梗参考" in hint
    finally:
        store.close()


def test_style_habits_vector_recall_threshold_and_dedup(tmp_path):
    """向量召回：相似度阈值过滤、近义条目去重、近义簇冷却共享。"""
    import chromadb
    import numpy as np

    from modules.memory.style_selector import select_style_habits
    from modules.memory.style_store import StyleStore
    from modules.memory.style_vector import StyleVectorIndex

    axes = {"惊": 0, "吃": 1, "图": 2}

    def fake_embed(texts):
        out = np.zeros((len(texts), 4), dtype=np.float32)
        for i, t in enumerate(texts):
            hit = False
            for ch, k in axes.items():
                if ch in t:
                    out[i, k] += 1.0
                    hit = True
            # 区分同簇近义条目：带 B 的略偏第 4 轴
            out[i, 3] = 0.3 if "B" in t else 0.0
            if not hit:
                out[i, 3] = 1.0
        return out / np.linalg.norm(out, axis=1, keepdims=True)

    store = StyleStore(str(tmp_path / "style.db"))
    try:
        store.record_habits(
            "1",
            [("震惊疑惑", "使用 何！？"), ("惊讶B", "使用 何！？B"), ("看到吃的", "复读 给我看饿了"), ("无关话题", "使用 xx")],
        )
        col = chromadb.EphemeralClient().get_or_create_collection(
            name="t_style", metadata={"hnsw:space": "cosine"}
        )
        idx = StyleVectorIndex(fake_embed, col, store)

        picked = select_style_habits(
            "1", "好惊讶", store=store, vector_index=idx, limit=3,
            cooldown_seconds=180.0, now=1000.0, min_similarity=0.5, dedup_similarity=0.9,
        )
        # 两条"惊"近义只留一条；"吃"/无关低于阈值不入选
        assert len(picked) == 1 and "何" in picked[0].style

        again = select_style_habits(
            "1", "好惊讶", store=store, vector_index=idx, limit=3,
            cooldown_seconds=180.0, now=1050.0, min_similarity=0.5, dedup_similarity=0.9,
        )
        assert again == []  # 近义簇共享冷却，另一条同簇也不会顶上来

        eat = select_style_habits(
            "1", "晚上想吃点什么", store=store, vector_index=idx, limit=3,
            cooldown_seconds=180.0, now=1060.0, min_similarity=0.5, dedup_similarity=0.9,
        )
        assert len(eat) == 1 and "饿" in eat[0].style
    finally:
        store.close()


async def test_style_habits_store_cooldown_and_extraction(tmp_path):
    """情境表达习惯累加计数、分词重叠选择 + 冷却防刷屏、以及仅从 user 消息抽取。"""
    import json
    from unittest.mock import AsyncMock, patch

    from modules.memory.style_learner import extract_styles_from_dialogue
    from modules.memory.style_selector import format_style_habits_hint, select_style_habits
    from modules.memory.style_store import StyleStore

    store = StyleStore(str(tmp_path / "style.db"))
    try:
        first = store.record_habits(
            "10001",
            [("游戏操作非常厉害惊叹", "使用 这么强！"), ("表示加班痛苦难受", "使用 真是坐牢啊"), ("早上打招呼", "使用 早安喵")],
        )
        assert len(first) == 3 and first[0].count == 1
        second = store.record_habits("10001", [("游戏操作非常厉害惊叹", "使用 这么强！")])
        assert second[0].count == 2

        picked = select_style_habits(
            "10001", "刚才那把游戏操作真的太厉害了", store=store, limit=2, cooldown_seconds=180.0, now=1000.0
        )
        assert len(picked) == 2 and picked[0].situation == "游戏操作非常厉害惊叹"
        first_ids = {h.id for h in picked}

        picked_again = select_style_habits(
            "10001", "游戏操作厉害", store=store, limit=2, cooldown_seconds=180.0, now=1060.0
        )
        assert len(picked_again) == 1 and picked_again[0].id not in first_ids
        hint = format_style_habits_hint(picked)
        assert "本群常用表达参考" in hint and "这么强" in hint

        dialogue = [
            {"role": "user", "content": "群友A: 我嘞个豆这也太强了"},
            {"role": "assistant", "content": "确实厉害呀"},
            {"role": "user", "content": "群友B: 对对对，真的离谱"},
            {"role": "user", "content": "群友C: 我嘞个豆，羡慕哭了"},
            {"role": "user", "content": "群友D: 狠狠支持了"},
        ]
        mock_resp = json.dumps([{"situation": "对某事表示惊叹", "style": "使用 我嘞个豆"}], ensure_ascii=False)
        with patch("modules.memory.style_learner._call_style_llm", new_callable=AsyncMock, return_value=mock_resp):
            saved = await extract_styles_from_dialogue("20002", dialogue, store=store)
        assert len(saved) == 1 and saved[0].style == "使用 我嘞个豆"
    finally:
        store.close()


