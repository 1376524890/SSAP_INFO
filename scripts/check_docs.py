"""Check the development sequence and repository-relative Markdown links."""
from pathlib import Path
import re

root = Path(__file__).resolve().parents[1]
docs = root / "docs"
SKIP = {".git", ".venv", "node_modules", "dist", "__pycache__", "playwright-report", "test-results", "static"}
prompts = sorted((docs / "prompts").glob("*.md"))
plan = (docs / "development.md").read_text()
names = re.findall(r"\]\(prompts/([^()]+\.md)\)", plan)
if not prompts or sorted(names) != [path.name for path in prompts]:
    raise SystemExit("Development sequence and prompt files differ")
for number, path in enumerate(prompts, start=1):
    body = path.read_text()
    if not path.name.startswith(f"{number:02d}-"):
        raise SystemExit(f"Missing or unordered task: {path}")
    for heading in ("### 实现范围", "### 自动测试与实测", "### 交付与合并"):
        if heading not in body:
            raise SystemExit(f"Missing {heading} in {path}")

documents = sorted(path for path in root.rglob("*.md") if not SKIP.intersection(path.relative_to(root).parts))
for path in documents:
    for link in re.findall(r"\]\(([^)]+)\)", path.read_text()):
        if "://" in link or link.startswith(("mailto:", "#")):
            continue
        target = link.split("#", 1)[0].split("?", 1)[0]
        if target and not (path.parent / target).exists():
            raise SystemExit(f"Broken link in {path.relative_to(root)}: {link}")
print(f"Validated {len(prompts)} ordered prompts and {len(documents)} Markdown files")
