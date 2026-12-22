"""Lint the whole bot: joins bot.py and every part in milo/ in load order and runs pyflakes on the result.

    python tools/lint.py

(pyflakes on a single part would report every name from the other parts as undefined, because the parts share one namespace.)
Exit code 0 = clean.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARK = "# The rest of the bot lives in the milo/ folder."


def main() -> int:
    head = (ROOT / "bot.py").read_text(encoding="utf-8")
    assert MARK in head and head.rstrip().endswith("_load_parts()"), "bot.py no longer ends with the part loader"
    head = head.rstrip()[:-len("_load_parts()")]                                   # the parts are joined below instead of executed
    names = __import__("re").search(r"PARTS = \((.*?)\)", (ROOT / "bot.py").read_text(encoding="utf-8"), __import__("re").S).group(1)
    parts = [n.strip().strip('"') for n in names.split(",") if n.strip()]
    for path in (ROOT / "milo").glob("*.py"):
        if path.stem not in parts:
            print(f"warning: milo/{path.name} is not listed in PARTS (it is never loaded)")
    pieces = [head] + [(ROOT / "milo" / f"{n}.py").read_text(encoding="utf-8") for n in parts]
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tmp:
        tmp.write("\n".join(pieces))
    result = subprocess.run([sys.executable, "-m", "pyflakes", tmp.name], capture_output=True, text=True)
    out = (result.stdout + result.stderr).replace(tmp.name, "<bot>")
    print(out.strip() or "pyflakes: clean")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
