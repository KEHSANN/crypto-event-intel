import os

PROJECT_DIR = "."

OUTPUT = "crypto_event_intel_code.txt"


# فایل‌هایی که نمی‌خواهیم استخراج شوند
IGNORE_FILES = {
    ".env",
    ".env.local",
    ".env.production",
    "crypto_event_intel_code.txt",
}

# پوشه‌های ممنوع
IGNORE_DIRS = {
    ".git",
    "__pycache__",
    "venv",
    ".venv",
    "env",
    "node_modules",
    ".idea",
    ".vscode",
    "logs",
    "data",
    "datasets",
    "models",
    "checkpoints"
}


# فقط کدها
EXTENSIONS = {
    ".py",
    ".js",
    ".ts",
    ".jsx",
    ".tsx",
    ".java",
    ".cpp",
    ".c",
    ".h",
    ".hpp",
    ".go",
    ".rs",
    ".php",
    ".rb",
    ".sh",
    ".sql",
    ".html",
    ".css",
    ".yaml",
    ".yml",
    ".json",
    ".md"
}


def is_code(filename):
    return os.path.splitext(filename)[1].lower() in EXTENSIONS


with open(OUTPUT, "w", encoding="utf-8") as out:

    for root, dirs, files in os.walk(PROJECT_DIR):

        # حذف پوشه‌های غیرضروری
        dirs[:] = [
            d for d in dirs 
            if d not in IGNORE_DIRS
        ]

        for file in files:

            if file in IGNORE_FILES:
                continue

            if not is_code(file):
                continue


            path = os.path.join(root, file)

            try:
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()


                out.write("\n")
                out.write("=" * 100)
                out.write("\n")
                out.write(f"FILE: {file}\n")
                out.write(f"PATH: {path}\n")
                out.write("=" * 100)
                out.write("\n\n")

                out.write(content)

                out.write("\n\n")


                print("Extracted:", path)


            except Exception as e:
                print("Skipped:", path, e)


print("\nFinished!")
print("Output:", OUTPUT)
