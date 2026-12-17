"""Run the test suite one test file at a time, each in its own Python process.

Why: the GUI tests open real windows and never close them all. Run as one process, the windows pile up, and a
later theme switch can stall the whole run for minutes or crash Qt. One process per file starts clean every time.

Usage (from the project folder, with the project's virtualenv):
    .venv\\Scripts\\python.exe scripts\\run_tests_per_file.py
    .venv\\Scripts\\python.exe scripts\\run_tests_per_file.py tests\\test_parser.py   (just some files)
"""
import glob
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PER_FILE_TIMEOUT_SEC = 900


def run_one(path: str) -> dict:
    started = time.time()
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", path, "-q", "-p", "no:warnings", "-rfE"],
            cwd=ROOT, capture_output=True, text=True, timeout=PER_FILE_TIMEOUT_SEC,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        code = "timeout"
    summary = next((l for l in reversed(out.splitlines()) if " in " in l and ("passed" in l or "failed" in l or "error" in l)), "")
    return {
        "file": os.path.relpath(path, ROOT),
        "exit": code,
        "summary": summary.strip("= ").strip() or ("no summary (crashed or timed out)" if code != 0 else "no tests"),
        "seconds": round(time.time() - started, 1),
        "failures": [l for l in out.splitlines() if l.startswith(("FAILED ", "ERROR "))],
    }


def main(argv: list) -> int:
    files = [os.path.join(ROOT, a) if not os.path.isabs(a) else a for a in argv] or \
        sorted(glob.glob(os.path.join(ROOT, "tests", "test_*.py")))
    results = []
    for path in files:
        result = run_one(path)
        results.append(result)
        status = "OK" if result["exit"] == 0 else f"PROBLEM (exit {result['exit']})"
        print(f"{status:24} {result['file']:55} {result['summary']}  [{result['seconds']}s]", flush=True)
        for line in result["failures"]:
            print(f"    {line}", flush=True)

    bad = [r for r in results if r["exit"] != 0]
    print(f"\n{len(results) - len(bad)} of {len(results)} files passed.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
