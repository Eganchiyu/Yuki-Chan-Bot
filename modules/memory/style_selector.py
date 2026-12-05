# modules/memory/style_selector.py
"""零延迟群聊情境表达选择器与上下文格式化。

根据当前用户输入，结合分词关键词重叠、群内流行度（count）与注入冷却，
为回复挑选少量贴合语境的群表达习惯参考，使 Yuki 能自然玩群梗而不硬凑。
"""

import re
import time
from typing import List, Optional, Set

import numpy as np

from modules.memory.style_store import StyleHabit, StyleStore, get_style_store
from utils.logger import get_logger

logger = get_logger("style_selector")

_TOKEN_RE = re.compile(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]{2,}")

try:
    import jieba  # type: ignore

    def _tokenize(text: str) -> Set[str]:
        words = {w.strip().lower() for w in jieba.cut(text or "") if len(w.strip()) >= 2}
        return words or set(_TOKEN_RE.findall((text or "").lower()))

except Exception:

    def _tokenize(text: str) -> Set[str]:
        return set(_TOKEN_RE.findall((text or "").lower()))


def _select_by_vector(
    index,
    chat_id: str,
    context_text: str,
    *,
    limit: int,
    cooldown_seconds: float,
    now: float,
    min_similarity: float,
    dedup_similarity: float,
) -> Optional[List[StyleHabit]]:
    """向量相似度召回：阈值过滤 + 近义去重（含冷却中近义簇）。索引未就绪返回 None。"""
    hits = index.search(chat_id, context_text, n_results=30)
    if hits is None:
        return None
    cooling_vecs: List[np.ndarray] = []
    ranked: List[tuple[float, StyleHabit, np.ndarray]] = []
    for habit, sim, vec in hits:
        if sim < min_similarity:
            continue
        if cooldown_seconds > 0 and habit.last_used_at > 0 and (now - habit.last_used_at) < cooldown_seconds:
            cooling_vecs.append(vec)
            continue
        ranked.append((sim + min(habit.count, 20) * 0.002, habit, vec))
    ranked.sort(key=lambda item: item[0], reverse=True)

    picked: List[StyleHabit] = []
    picked_vecs: List[np.ndarray] = []
    for _, habit, vec in ranked:
        if len(picked) >= max(1, int(limit)):
            break
        if any(float(vec @ other) >= dedup_similarity for other in picked_vecs + cooling_vecs):
            continue
        picked.append(habit)
        picked_vecs.append(vec)
    return picked


def select_style_habits(
    chat_id: str,
    context_text: str,
    *,
    store: Optional[StyleStore] = None,
    limit: int = 3,
    cooldown_seconds: float = 180.0,
    now: Optional[float] = None,
    vector_index=None,
    min_similarity: float = 0.55,
    dedup_similarity: float = 0.82,
) -> List[StyleHabit]:
    """为当前对话挑选最贴合的表达习惯（零 LLM 开销）。

    优先向量相似度召回（`vector_index`，未显式传入且未指定 store 时取全局索引）；
    索引不可用时回退到分词重叠打分。向量索引还在后台建库时本轮不注入。
    """
    target_store = store or get_style_store()
    current_ts = float(now) if now is not None else time.time()

    index = vector_index
    if index is None and store is None:
        try:
            from modules.memory.style_vector import get_style_vector_index

            index = get_style_vector_index()
        except Exception as exc:
            logger.debug(f"[Style] 向量索引不可用，回退关键词召回: {exc}")
    if index is not None:
        try:
            picked = _select_by_vector(
                index, str(chat_id), context_text,
                limit=limit, cooldown_seconds=cooldown_seconds, now=current_ts,
                min_similarity=min_similarity, dedup_similarity=dedup_similarity,
            )
            if picked is None:
                return []
            target_store.mark_used([h.id for h in picked if h.id is not None], timestamp=current_ts)
            return picked
        except Exception as exc:
            logger.warning(f"[Style] 向量召回失败，回退关键词召回: {exc}")

    candidates = target_store.get_active_habits(str(chat_id), limit=60)
    if not candidates:
        return []
    query_tokens = _tokenize(context_text)

    scored: List[tuple[float, StyleHabit]] = []
    for habit in candidates:
        # 冷却期内不重复推荐同一句，避免变复读机
        if cooldown_seconds > 0 and habit.last_used_at > 0:
            if (current_ts - habit.last_used_at) < cooldown_seconds:
                continue

        habit_tokens = _tokenize(f"{habit.situation} {habit.style}")
        overlap = len(query_tokens & habit_tokens) if (query_tokens and habit_tokens) else 0
        # 语义词重叠优先，其次叠加群内使用频次（上限封顶避免单一梗霸榜）
        score = overlap * 10.0 + min(habit.count, 20) * 0.5
        scored.append((score, habit))

    if not scored:
        return []

    scored.sort(key=lambda item: item[0], reverse=True)
    picked = [habit for _, habit in scored[: max(1, int(limit))]]
    target_store.mark_used([h.id for h in picked if h.id is not None], timestamp=current_ts)
    return picked


def format_style_habits_hint(habits: List[StyleHabit]) -> str:
    """将选中的表达习惯格式化为精简系统参考提示。"""
    if not habits:
        return ""
    lines = [
        "【本群常用表达参考】（群友在以下情境常这样说话；语境自然贴合时可顺手化用，"
        "但必须保持 Yuki 自己的少女口吻，不要生硬套用）："
    ]
    for habit in habits:
        lines.append(f"- 当「{habit.situation}」时：{habit.style}")
    return "\n".join(lines)
