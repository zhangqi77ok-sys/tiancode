"""Dependency-free symbol reference graph and personalized PageRank for repo map file ranking."""

import re
from collections import Counter
from pathlib import Path
from typing import Dict, List, Sequence, Set, Tuple

MAX_RANK_FILE_BYTES = 512 * 1024
PAGERANK_DAMPING = 0.85
PAGERANK_ITERATIONS = 30
FOCUS_WEIGHT = 20.0
MAX_DEFINERS_PER_SYMBOL = 5
MIN_SYMBOL_LENGTH = 4

_DEF_RE = re.compile(
    r"\b(?:def|class|function|func|fn|interface|struct|enum|trait|type|record)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b")
_GENERIC_NAMES = frozenset({
    "self", "None", "True", "False", "main", "init", "test", "tests", "setup", "run", "get", "set",
    "data", "value", "result", "name", "args", "kwargs", "config", "return", "import", "from", "class",
    "function", "const", "this", "null", "undefined", "string", "number", "error", "index", "default",
})


def _read_text(path: Path) -> str:
    """Read a bounded source file as text; unreadable or oversized files contribute nothing."""
    try:
        if path.stat().st_size > MAX_RANK_FILE_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _collect_definitions(texts: Dict[str, str]) -> Dict[str, Set[str]]:
    """Map each meaningful defined symbol name to the files that define it."""
    definers: Dict[str, Set[str]] = {}
    for rel, text in texts.items():
        for name in set(_DEF_RE.findall(text)):
            if len(name) >= MIN_SYMBOL_LENGTH and name not in _GENERIC_NAMES:
                definers.setdefault(name, set()).add(rel)
    return {k: v for k, v in definers.items() if len(v) <= MAX_DEFINERS_PER_SYMBOL}


def _build_edges(texts: Dict[str, str], definers: Dict[str, Set[str]]) -> Dict[str, Dict[str, float]]:
    """Build weighted referencer -> definer edges from identifier occurrences."""
    edges: Dict[str, Dict[str, float]] = {rel: {} for rel in texts}
    for rel, text in texts.items():
        counts = Counter(tok for tok in _IDENT_RE.findall(text) if tok in definers)
        for name, count in counts.items():
            for target in definers[name]:
                if target != rel:
                    # 引用次数取平方根，防止单个高频符号主导排名
                    edges[rel][target] = edges[rel].get(target, 0.0) + count ** 0.5
    return edges


def _focus_vector(texts: Dict[str, str], definers: Dict[str, Set[str]], focus: Sequence[str]) -> Dict[str, float]:
    """Personalization weights: files matching focus paths or defining focus symbols get boosted."""
    terms = [t.strip().lower() for t in focus if t and t.strip()]
    weights = {rel: 1.0 for rel in texts}
    if not terms:
        return weights
    lowered_defs = {name.lower(): files for name, files in definers.items()}
    for term in terms:
        for rel in texts:
            if term in rel.lower():
                weights[rel] = FOCUS_WEIGHT
        for rel in lowered_defs.get(term, set()):
            weights[rel] = FOCUS_WEIGHT
    return weights


def _pagerank(edges: Dict[str, Dict[str, float]], personalization: Dict[str, float]) -> Dict[str, float]:
    """Power-iteration personalized PageRank; dangling mass is redistributed by personalization."""
    nodes = list(edges)
    total_p = sum(personalization.values()) or 1.0
    restart = {n: personalization.get(n, 0.0) / total_p for n in nodes}
    rank = dict(restart)
    out_weight = {n: sum(edges[n].values()) for n in nodes}
    for _ in range(PAGERANK_ITERATIONS):
        dangling = sum(rank[n] for n in nodes if out_weight[n] == 0)
        nxt = {n: (1 - PAGERANK_DAMPING + PAGERANK_DAMPING * dangling) * restart[n] for n in nodes}
        for src in nodes:
            if out_weight[src] == 0:
                continue
            share = PAGERANK_DAMPING * rank[src] / out_weight[src]
            for dst, weight in edges[src].items():
                nxt[dst] += share * weight
        rank = nxt
    return rank


def rank_source_files(files: Sequence[Tuple[str, Path]], focus: Sequence[str] = ()) -> List[str]:
    """Return relative paths ordered by personalized PageRank over the symbol reference graph."""
    texts = {rel: _read_text(path) for rel, path in files}
    if not texts:
        return []
    definers = _collect_definitions(texts)
    rank = _pagerank(_build_edges(texts, definers), _focus_vector(texts, definers, focus))
    order = {rel: idx for idx, (rel, _) in enumerate(files)}
    return sorted(texts, key=lambda rel: (-rank.get(rel, 0.0), order[rel]))
