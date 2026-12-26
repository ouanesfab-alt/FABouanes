"""Print a static ERP source inventory without importing the application."""

import ast
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VERBS = {"get", "put", "post", "patch", "delete", "websocket", "api_route"}


def inventory():
    sources = {}
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_bytes(), filename=str(path))
        entries = {"tables": [], "functions": [], "routes": []}
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and any(keyword.arg == "table" for keyword in node.keywords):
                entries["tables"].append(node.name)
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            entries["functions"].append(f"{node.name}:{node.lineno}")
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Call) and getattr(decorator.func, "attr", "") in VERBS:
                    entries["routes"].append({"handler": node.name, "declaration": ast.unparse(decorator)})
        sources[path.relative_to(ROOT).as_posix()] = entries
    return {
        "python": sources,
        "templates": sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "templates").rglob("*.html")),
        "assets": sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "static").rglob("*")
                         if path.suffix in {".js", ".css"}),
    }


if __name__ == "__main__":
    print(json.dumps(inventory(), indent=2))
