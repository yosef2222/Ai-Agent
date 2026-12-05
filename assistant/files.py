import os
import re
from pathlib import Path


class Files:
    def __init__(self, root):
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve()

    def resolve(self, path):
        p = (self.root / path).resolve()
        if not p.is_relative_to(self.root):
            raise PermissionError("Путь выходит за пределы workspace")
        return p

    def read(self, path):
        p = self.resolve(path)
        if p.stat().st_size > 128_000:
            raise ValueError("Файл слишком большой; лимит 128 KB")
        return p.read_text(encoding="utf-8")

    def write(self, path, content):
        if len(content.encode()) > 128_000:
            raise ValueError("Файл слишком большой")
        p = self.resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return {"path": str(p.relative_to(self.root)), "bytes": len(content.encode())}

    def edit(self, path, old, new):
        text = self.read(path)
        if not old or text.count(old) != 1:
            raise ValueError("old должен встречаться ровно один раз")
        return self.write(path, text.replace(old, new, 1))

    def tree(self, path=".", depth=3):
        depth = max(0, min(int(depth), 8))
        base = self.resolve(path)
        result = []
        def visit(p, level):
            if len(result) >= 500:
                return
            for child in sorted(p.iterdir(), key=lambda p: p.name):
                if child.name in {".git", "node_modules", ".venv", "__pycache__"}:
                    continue
                if child.is_symlink():
                    result.append("  "*level + child.name + " -> [symlink, skipped]")
                    continue
                result.append("  "*level + child.name + ("/" if child.is_dir() else ""))
                if child.is_dir() and level < depth-1:
                    visit(child, level+1)
                if len(result) >= 500:
                    break
        if depth:
            visit(base, 0)
        return "\n".join(result)

    def instructions(self, path="."):
        target = self.resolve(path)
        directory = target if target.is_dir() else target.parent
        chain = [self.root]
        relative = directory.relative_to(self.root)
        current = self.root
        for part in relative.parts:
            current /= part
            chain.append(current)
        result = []
        for p in chain:
            if (p / "AGENTS.md").is_file():
                result.append(f"--- {p.relative_to(self.root)}/AGENTS.md ---\n" + self.read(str((p / 'AGENTS.md').relative_to(self.root))))
        return "\n".join(result)

    def skills(self):
        result = []
        directory = self.root / ".skills"
        if directory.exists():
            for path in sorted(directory.glob("*/SKILL.md")):
                if path.is_symlink() or path.parent.is_symlink():
                    continue
                text = self.read(str(path.relative_to(self.root)))
                name = re.search(r"^name:\s*(.+)$", text, re.M)
                desc = re.search(r"^description:\s*(.+)$", text, re.M)
                result.append({"name": name.group(1).strip() if name else path.parent.name,
                    "description": desc.group(1).strip() if desc else "", "path": str(path.relative_to(self.root))})
        return result
