"""최종 리포트 다운로드용 변환 (마크다운 → PDF).

마크다운 → HTML(markdown 패키지) → PDF(xhtml2pdf). 한글이 깨지지 않도록 시스템의 한글 TTF 글꼴을 등록한다.
"""
import io
import re
from pathlib import Path

import markdown
from reportlab.lib.fonts import addMapping
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from xhtml2pdf import pisa
from xhtml2pdf.default import DEFAULT_FONT

# 한글 TTF 글꼴 후보 (먼저 찾은 것 사용). .ttc 는 지원하지 않아 .ttf 만.
FONT_CANDIDATES = [
    (Path("C:/Windows/Fonts/malgun.ttf"), Path("C:/Windows/Fonts/malgunbd.ttf")),          # Windows 맑은 고딕
    (Path("/usr/share/fonts/truetype/nanum/NanumGothic.ttf"),
     Path("/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf")),                          # Linux 나눔고딕
    (Path("/Library/Fonts/NanumGothic.ttf"), Path("/Library/Fonts/NanumGothicBold.ttf")),   # macOS (나눔고딕 설치 시)
]

CSS = """
@page { size: A4; margin: 18mm 15mm; }
body { font-family: KR; font-size: 10pt; line-height: 1.5; }
h1 { font-size: 17pt; border-bottom: 1px solid #333; padding-bottom: 3pt; }
h2 { font-size: 14pt; margin-top: 12pt; }
h3 { font-size: 12pt; }
h1, h2, h3, h4, strong, b, th { font-family: KR; font-weight: bold; }
table { width: 100%; margin: 4pt 0 8pt 0; }
th, td { border: 0.5pt solid #888; padding: 3pt 4pt; font-size: 8.5pt; vertical-align: top; }
th { background-color: #eeeeee; }
code { font-family: KR; background-color: #f3f3f3; }
blockquote { color: #444; border-left: 2pt solid #bbb; padding-left: 6pt; }
a { color: #1a4fa0; text-decoration: none; }
"""


def find_korean_font() -> tuple[Path, Path]:
    for regular, bold in FONT_CANDIDATES:
        if regular.exists():
            return regular, bold if bold.exists() else regular
    raise RuntimeError("PDF 에 쓸 한글 글꼴(.ttf)을 찾지 못했습니다. "
                       "local_demo/pipeline/export.py 의 FONT_CANDIDATES 에 글꼴 경로를 추가하세요.")


_registered = False


def register_korean_font() -> None:
    """한글 글꼴을 reportlab 에 'KR' 이름으로 등록 (Windows 경로는 CSS @font-face 로 못 읽어서 직접 등록)."""
    global _registered
    if _registered:
        return
    regular, bold = find_korean_font()
    pdfmetrics.registerFont(TTFont("KR", str(regular)))
    pdfmetrics.registerFont(TTFont("KR-Bold", str(bold)))
    addMapping("KR", 0, 0, "KR"); addMapping("KR", 0, 1, "KR")
    addMapping("KR", 1, 0, "KR-Bold"); addMapping("KR", 1, 1, "KR-Bold")
    DEFAULT_FONT["kr"] = "KR"  # CSS 의 font-family: KR 을 등록한 글꼴로 연결
    _registered = True


# 한글 글꼴(맑은 고딕 등)에 없는 기호 → 글꼴에 있는 비슷한 기호 (그대로 두면 PDF 에서 빈칸으로 나옴)
# 예: LLM 이 증감에 쓰는 수학 마이너스 '−'(U+2212) 가 빠지면 '−9.4%' 가 '9.4%' 처럼 보여 의미가 뒤집힌다
GLYPH_FALLBACK = {
    "−": "-",    # − 수학 마이너스
    "️": "",     # 이모지 표시 선택자 (⚠️ 의 뒷부분)
    "⚠": "※",    # ⚠ 주의
    "✅": "○",    # ✅
    "\U0001f53c": "▲",  # 🔼 상승
    "\U0001f53d": "▼",  # 🔽 하락
    "➖": "-",    # ➖ 보합
}


def replace_missing_glyphs(text: str) -> str:
    """글꼴에 없는 기호를 GLYPH_FALLBACK 으로 바꾼다 (PDF 전용 — MD 원문은 그대로)."""
    return text.translate({ord(k): v for k, v in GLYPH_FALLBACK.items()})


def markdown_to_html(md_text: str) -> str:
    md_text = re.sub(r"<!--.*?-->", "", md_text, flags=re.S)  # 검증 상태 주석 등 제거
    md_text = replace_missing_glyphs(md_text)
    # LLM 이 쓰는 2칸 들여쓰기 하위 목록을 markdown 패키지가 인식하는 4칸 기준으로 맞춤
    md_text = re.sub(r"^( +)(?=[-*+] |\d+\. )", lambda m: " " * (len(m.group(1)) * 2), md_text, flags=re.M)
    body = markdown.markdown(md_text, extensions=["tables", "sane_lists", "fenced_code"])
    body = re.sub(r"<td>(.*?)</td>", lambda m: f"<td>{_shorten_urls(m.group(1))}</td>", body, flags=re.S)
    return f'<html><head><meta charset="utf-8"><style>{CSS}</style></head><body>{body}</body></html>'


def _shorten_urls(cell: str) -> str:
    """표 칸 안의 긴 URL 은 줄바꿈이 안 돼 페이지 밖으로 넘치므로, 도메인만 보이는 클릭 가능한 링크로 바꾼다."""
    def link(m: re.Match) -> str:
        url = m.group(0)
        domain = re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
        return f'<a href="{url}">{domain}</a>'
    return re.sub(r'(?<!["=>])https?://[^\s<"]+', link, cell)


def markdown_to_pdf(md_text: str) -> bytes:
    """마크다운 리포트를 PDF 바이트로 변환 (실패 시 RuntimeError)."""
    register_korean_font()
    out = io.BytesIO()
    result = pisa.CreatePDF(markdown_to_html(md_text), dest=out, encoding="utf-8")
    if result.err:
        raise RuntimeError(f"PDF 변환 실패 (오류 {result.err}건)")
    return out.getvalue()
