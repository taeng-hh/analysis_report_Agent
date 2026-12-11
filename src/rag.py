"""knowledge/*.md 기준 문서를 RAG 로 조회하는 모듈.

- 청킹: `##` 제목 하나 = 청크 하나 (knowledge 문서의 [BL-00] / [VC-00] 인덱싱 규칙)
- 검색: 외부 임베딩 API 없이 동작하는 키워드 검색 (단어 + 한글 2글자 단위, BM25 방식 점수)
- 섹션 ID([BL-05], [VC-05-3] 등)로 직접 조회하거나, 청크 안에서 인용한 섹션을 함께 가져올 수 있음

사용 예:
    from src.rag import retrieve, get_section

    chunks = retrieve("개인정보 포함 여부 판정 조건", k=2, doc_id="VERIFY")
    bl05 = get_section("BL-05")
"""
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"

_SECTION_RE = re.compile(r"^##\s+\[([A-Z]+-\d+)\]\s*(.*)$")
_REF_RE = re.compile(r"\[([A-Z]+-\d+)(?:-\d+)?\]")
_WORD_RE = re.compile(r"[0-9A-Za-z가-힣_]+")


@dataclass
class Chunk:
    section_id: str          # 예: VC-05
    title: str               # 예: 검증 영역 5 — 내부 사용자 개인정보 미포함 조건 (Privacy)
    text: str                # 제목 포함 청크 전체
    doc_id: str              # 예: VERIFY, BASELINE
    version: str
    updated: str
    source: str              # 파일명
    tokens: Counter = field(default_factory=Counter, repr=False)

    def references(self) -> list[str]:
        """청크가 인용한 다른 섹션 ID (자기 자신 제외, 등장 순서 유지)."""
        refs = dict.fromkeys(_REF_RE.findall(self.text))
        refs.pop(self.section_id, None)
        return list(refs)


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for word in _WORD_RE.findall(text.lower()):
        tokens.append(word)
        if re.search(r"[가-힣]", word) and len(word) > 2:
            tokens.extend(word[i:i + 2] for i in range(len(word) - 1))
    return tokens


def _parse_frontmatter(lines: list[str]) -> dict[str, str]:
    meta: dict[str, str] = {}
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            if ":" in line:
                key, value = line.split(":", 1)
                meta[key.strip()] = value.strip()
    return meta


def _parse_file(path: Path) -> list[Chunk]:
    lines = path.read_text(encoding="utf-8").splitlines()
    meta = _parse_frontmatter(lines)
    chunks: list[Chunk] = []
    current: tuple[str, str] | None = None
    body: list[str] = []

    def flush():
        if current:
            text = "\n".join(body).strip().rstrip("-").strip()
            chunks.append(Chunk(
                section_id=current[0], title=current[1], text=text,
                doc_id=meta.get("doc_id", path.stem.upper()),
                version=meta.get("version", ""), updated=meta.get("updated", ""),
                source=path.name, tokens=Counter(_tokenize(text)),
            ))

    for line in lines:
        m = _SECTION_RE.match(line)
        if m:
            flush()
            current, body = (m.group(1), m.group(2).strip()), [line]
        elif current:
            body.append(line)
    flush()
    return chunks


@lru_cache(maxsize=1)
def load_chunks() -> tuple[Chunk, ...]:
    """knowledge/ 아래 모든 .md 문서를 청크로 읽는다 (프로세스당 1회)."""
    chunks: list[Chunk] = []
    for path in sorted(KNOWLEDGE_DIR.glob("*.md")):
        chunks.extend(_parse_file(path))
    return tuple(chunks)


def get_section(section_id: str) -> Chunk | None:
    """섹션 ID로 청크 조회. 'VC-05-3' 처럼 세부 항목 ID를 주면 상위 섹션(VC-05)을 반환."""
    base = "-".join(section_id.strip("[]").split("-")[:2])
    return next((c for c in load_chunks() if c.section_id == base), None)


def retrieve(query: str, k: int = 3, doc_id: str | None = None,
             exclude: set[str] | None = None) -> list[Chunk]:
    """질의와 가장 관련 있는 청크 k개 (BM25 점수 순)."""
    pool = [c for c in load_chunks()
            if (doc_id is None or c.doc_id == doc_id)
            and c.section_id not in (exclude or set())]
    if not pool:
        return []

    n = len(pool)
    avg_len = sum(sum(c.tokens.values()) for c in pool) / n
    q_tokens = set(_tokenize(query))
    k1, b = 1.5, 0.75

    def score(chunk: Chunk) -> float:
        length = sum(chunk.tokens.values())
        total = 0.0
        for t in q_tokens:
            tf = chunk.tokens.get(t, 0)
            if not tf:
                continue
            df = sum(1 for c in pool if t in c.tokens)
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            total += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / avg_len))
        return total

    ranked = sorted(((score(c), c) for c in pool), key=lambda x: x[0], reverse=True)
    return [c for s, c in ranked[:k] if s > 0]


def build_context(chunks: list[Chunk], with_references: bool = True,
                  max_references: int = 8, exclude_refs: frozenset[str] = frozenset()) -> str:
    """검색된 청크(+인용된 섹션)를 프롬프트에 넣을 문자열로 만든다.
    exclude_refs: 인용돼도 따라 넣지 않을 섹션 ID (예: 주간 리포트 검증에 장기 리포트 전용 섹션 제외)."""
    seen: dict[str, Chunk] = {c.section_id: c for c in chunks}
    if with_references:
        for chunk in chunks:
            for ref in chunk.references():
                if len(seen) >= len(chunks) + max_references:
                    break
                if ref in exclude_refs:
                    continue
                ref_chunk = get_section(ref)
                if ref_chunk and ref_chunk.section_id not in seen:
                    seen[ref_chunk.section_id] = ref_chunk
    return "\n\n---\n\n".join(
        f"<!-- {c.source} {c.section_id} v{c.version} -->\n{c.text}" for c in seen.values()
    )
