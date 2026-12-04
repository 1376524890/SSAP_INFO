"""Check the development sequence and repository-relative Markdown links."""
from pathlib import Path
import re

root = Path(__file__).resolve().parents[1]
docs = root / "docs"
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
for path in [root / "README.md", *docs.rglob("*.md")]:
    for link in re.findall(r"\]\(([^)]+)\)", path.read_text()):
        if "://" not in link and not (path.parent / link.split("#")[0]).is_file():
            raise SystemExit(f"Broken link in {path}: {link}")
print(f"Validated {len(prompts)} ordered prompts and all local document links")
