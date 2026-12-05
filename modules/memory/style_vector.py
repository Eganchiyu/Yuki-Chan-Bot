# modules/memory/style_vector.py
"""表达习惯向量索引：Chroma 独立 collection + 共享 text2vec 嵌入模型。

只负责「习惯文本 -> 向量」的增量同步与相似度检索；习惯本体仍由 StyleStore 持久化。
习惯文本入库后不可变（norm_key 唯一），因此以 habit.id 是否已在 collection 判定同步状态。
"""

import threading
from typing import Callable, Dict, List, Optional, Set, Tuple

import numpy as np

from modules.memory.style_store import StyleHabit, StyleStore
from utils.logger import get_logger

logger = get_logger("style_vector")

_COLLECTION_NAME = "style_habits"
_SYNC_INLINE_MAX = 8  # 缺失条目不超过该数则同步编码，否则转后台线程
_QUERY_TAIL_CHARS = 240  # 只取最近的对话尾部作为查询


def habit_embed_text(habit: StyleHabit) -> str:
    return f"{habit.situation}：{habit.style}"


class StyleVectorIndex:
    def __init__(
        self,
        embed_fn: Callable[[List[str]], np.ndarray],
        collection,
        store: StyleStore,
    ) -> None:
        self._embed = embed_fn
        self._col = collection
        self._store = store
        self._lock = threading.Lock()
        self._synced: Dict[str, Set[int]] = {}
        self._bg_running: Set[str] = set()

    def _load_synced_locked(self, cid: str) -> Set[int]:
        if cid not in self._synced:
            got = self._col.get(where={"chat_id": cid}, include=[])
            self._synced[cid] = {int(i) for i in got["ids"]}
        return self._synced[cid]

    def _sync_missing(self, cid: str, missing: List[StyleHabit]) -> None:
        for start in range(0, len(missing), 64):
            batch = missing[start : start + 64]
            vecs = self._embed([habit_embed_text(h) for h in batch])
            with self._lock:
                self._col.upsert(
                    ids=[str(h.id) for h in batch],
                    embeddings=[v.tolist() for v in vecs],
                    documents=[habit_embed_text(h) for h in batch],
                    metadatas=[{"chat_id": cid} for _ in batch],
                )
                self._load_synced_locked(cid).update(int(h.id) for h in batch)

    def _bg_sync(self, cid: str, missing: List[StyleHabit]) -> None:
        try:
            self._sync_missing(cid, missing)
            logger.info(f"[StyleVector] [{cid}] 后台同步 {len(missing)} 条习惯向量完成")
        except Exception as exc:
            logger.warning(f"[StyleVector] [{cid}] 后台同步失败: {exc}")
        finally:
            with self._lock:
                self._bg_running.discard(cid)

    def ensure_ready(self, cid: str, active: List[StyleHabit]) -> bool:
        """返回该群索引是否已就绪；大量缺失时触发后台同步并返回 False。"""
        with self._lock:
            synced = self._load_synced_locked(cid)
            if cid in self._bg_running:
                return False
        missing = [h for h in active if h.id is not None and int(h.id) not in synced]
        if not missing:
            return True
        if len(missing) <= _SYNC_INLINE_MAX:
            self._sync_missing(cid, missing)
            return True
        with self._lock:
            if cid in self._bg_running:
                return False
            self._bg_running.add(cid)
        threading.Thread(target=self._bg_sync, args=(cid, missing), daemon=True).start()
        return False

    def search(
        self, chat_id: str, context_text: str, *, n_results: int = 30
    ) -> Optional[List[Tuple[StyleHabit, float, np.ndarray]]]:
        """按相似度降序返回 (习惯, 余弦相似度, 向量)；索引未就绪返回 None。"""
        cid = str(chat_id)
        active = self._store.get_active_habits(cid, limit=5000)
        if not active:
            return []
        if not self.ensure_ready(cid, active):
            return None
        text = (context_text or "").strip()[-_QUERY_TAIL_CHARS:]
        if not text:
            return []
        qvec = self._embed([text])[0]
        res = self._col.query(
            query_embeddings=[qvec.tolist()],
            n_results=max(1, int(n_results)),
            where={"chat_id": cid},
            include=["distances", "embeddings"],
        )
        by_id = {int(h.id): h for h in active if h.id is not None}
        out: List[Tuple[StyleHabit, float, np.ndarray]] = []
        for hid, dist, vec in zip(res["ids"][0], res["distances"][0], res["embeddings"][0]):
            habit = by_id.get(int(hid))
            if habit is not None:
                out.append((habit, 1.0 - float(dist), np.asarray(vec, dtype=np.float32)))
        return out


_default_index: Optional[StyleVectorIndex] = None
_default_lock = threading.Lock()


def get_style_vector_index() -> StyleVectorIndex:
    global _default_index
    with _default_lock:
        if _default_index is None:
            from config import cfg
            from modules.memory.style_store import get_style_store
            from utils.download_model import get_chroma_client, get_embed_model

            model = get_embed_model(cfg.EMBED_MODEL)
            col = get_chroma_client(cfg.VECTOR_DB_PATH).get_or_create_collection(
                name=_COLLECTION_NAME, metadata={"hnsw:space": "cosine"}
            )

            def embed(texts: List[str]) -> np.ndarray:
                return model.encode(texts, normalize_embeddings=True, batch_size=64)

            _default_index = StyleVectorIndex(embed, col, get_style_store())
        return _default_index
