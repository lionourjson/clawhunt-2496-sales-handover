"""导出 FastAPI OpenAPI 描述文档到 docs/openapi.json。"""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import create_app


def main() -> None:
    app = create_app()
    out = ROOT / "docs" / "openapi.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2), encoding="utf-8")
    app.state.engine.dispose()
    print(f"Exported OpenAPI spec to {out}")


if __name__ == "__main__":
    main()
