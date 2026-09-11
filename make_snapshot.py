from pathlib import Path

ROOT = Path("/root/crypto-event-intel")
OUTPUT = ROOT / "project_snapshot.txt"

# فایل‌ها/پوشه‌هایی که نباید وارد snapshot شوند
EXCLUDED_DIRS = {
    ".venv",
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
}

EXCLUDED_FILES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    OUTPUT.name,
}

# فایل‌های تست
TEST_NAME_PARTS = {
    "test",
    "tests",
}

# فایل‌های متنی/کدی که می‌خواهیم جمع کنیم
ALLOWED_EXTENSIONS = {
    ".py",
    ".txt",
    ".md",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".sh",
    ".sql",
    ".html",
    ".css",
    ".js",
    ".ts",
}

# این فایل‌ها در پروژه ممکن است لازم باشند ولی کد/متن اصلی نیستند
IGNORED_EXTENSIONS = {
    ".pyc",
    ".pyo",
    ".so",
    ".dll",
    ".exe",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
}


def is_test_file(path: Path) -> bool:
    """
    فایل‌های تست را حذف می‌کند.
    مثال:
      test_x.py
      x_test.py
      tests.py
      tests/something.py
      test_something/
    """

    parts_lower = {
        part.lower()
        for part in path.parts
    }

    # اگر داخل پوشه tests باشد
    if "tests" in parts_lower:
        return True

    name = path.name.lower()

    if name.startswith("test_"):
        return True

    if name.endswith("_test.py"):
        return True

    if name == "tests.py":
        return True

    return False


def should_include(path: Path) -> bool:
    # فایل‌های exclude شده
    if path.name in EXCLUDED_FILES:
        return False

    # تست‌ها
    if is_test_file(path):
        return False

    # extension
    suffix = path.suffix.lower()

    if suffix in IGNORED_EXTENSIONS:
        return False

    if suffix not in ALLOWED_EXTENSIONS:
        return False

    return True


def build_tree(root: Path) -> list[str]:
    lines = []

    def walk(directory: Path, prefix: str = ""):
        entries = []

        for item in directory.iterdir():

            if item.is_dir():
                if item.name in EXCLUDED_DIRS:
                    continue

                # پوشه تست
                if item.name.lower() in {"test", "tests"}:
                    continue

                entries.append(item)

            elif item.is_file():
                if should_include(item):
                    entries.append(item)

        entries.sort(
            key=lambda p: (
                p.is_file(),
                p.name.lower(),
            )
        )

        for index, item in enumerate(entries):
            is_last = index == len(entries) - 1
            branch = "└── " if is_last else "├── "
            next_prefix = prefix + (
                "    " if is_last else "│   "
            )

            lines.append(
                f"{prefix}{branch}{item.name}"
            )

            if item.is_dir():
                walk(
                    item,
                    next_prefix,
                )

    lines.append(root.name)
    walk(root)

    return lines


def read_text_file(path: Path) -> str:
    try:
        return path.read_text(
            encoding="utf-8",
            errors="replace",
        )
    except Exception as exc:
        return (
            f"[ERROR READING FILE] "
            f"{type(exc).__name__}: {exc}"
        )


def collect_files(root: Path) -> list[Path]:
    files = []

    for path in root.rglob("*"):

        if not path.is_file():
            continue

        # حذف پوشه‌های خاص
        relative_parts = path.relative_to(root).parts

        if any(
            part in EXCLUDED_DIRS
            for part in relative_parts
        ):
            continue

        if should_include(path):
            files.append(path)

    files.sort(
        key=lambda p: str(
            p.relative_to(root)
        ).lower()
    )

    return files


def build_snapshot() -> None:

    if not ROOT.exists():
        raise SystemExit(
            f"Project directory not found: {ROOT}"
        )

    # ---------------------------------------------------------
    # TREE
    # ---------------------------------------------------------

    tree = build_tree(ROOT)

    output = []

    output.append(
        "CRYPTO EVENT INTELLIGENCE PROJECT SNAPSHOT"
    )

    output.append(
        "=" * 80
    )

    output.append("")

    output.append(
        "PROJECT TREE"
    )

    output.append(
        "-" * 80
    )

    output.extend(tree)

    output.append("")
    output.append("")
    output.append(
        "SOURCE FILES"
    )

    output.append(
        "=" * 80
    )

    # ---------------------------------------------------------
    # FILE CONTENTS
    # ---------------------------------------------------------

    files = collect_files(ROOT)

    for path in files:

        relative = path.relative_to(ROOT)

        output.append("")
        output.append("")
        output.append(
            f"FILE: {relative}"
        )

        output.append(
            "-" * 80
        )

        content = read_text_file(path)

        output.append(content)

        output.append(
            "\n"
            + "=" * 80
        )

    OUTPUT.write_text(
        "\n".join(output),
        encoding="utf-8",
    )

    print(
        f"Snapshot created: {OUTPUT}"
    )

    print(
        f"Files included: {len(files)}"
    )

    print(
        f"Output size: {OUTPUT.stat().st_size / 1024:.1f} KB"
    )


if __name__ == "__main__":
    build_snapshot()
