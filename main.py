"""실행 진입점: python main.py "12월 1주차 운영 리포트" """
import sys
from pathlib import Path

from src.graph import build_graph


def main():
    request = sys.argv[1] if len(sys.argv) > 1 else "주간 서비스 운영 리포트"
    graph = build_graph()
    result = graph.invoke({"request": request, "revision_count": 0})

    out_dir = Path("outputs")
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / "report.md"
    out_path.write_text(result.get("final_report", ""), encoding="utf-8")
    print(f"리포트 저장: {out_path}")


if __name__ == "__main__":
    main()
