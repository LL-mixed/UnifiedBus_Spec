"""reinstall.py <repo> <list-file> [workers] : re-run the pipeline on every listed figure with the current code and
install the ones that pass; the bitmaps are restored from git HEAD when the working tree no longer has them.
A figure that does not pass loses its installed TikZ source again (the bitmap stays in use).
Output: one line per figure + the 'unusual words' reported by the pipeline (for the spelling audit)."""
import concurrent.futures as cf
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # the tools live next to this file
from common import git_env     # noqa: E402

REPO = "/Volumes/repos/docs/ub_spec2.1"
LIST = sys.argv[2] if len(sys.argv) > 2 else "ok_list.txt"
WORKERS = int(sys.argv[3]) if len(sys.argv) > 3 else 4
PY = os.path.expanduser("~/pdf2tex-venv/bin/python")


def one(name):
    ch, base = name.split("/")
    png = os.path.join(REPO, "figures", ch, base + ".png")
    tex = os.path.join(REPO, "figures", "tikz", ch, base + ".tex")
    if not os.path.exists(png):
        r = subprocess.run(["git", "-C", REPO, "checkout", "HEAD", "--", "figures/" + name + ".png"],
                           capture_output=True, text=True,
                           env=dict(git_env(), GIT_CONFIG_VALUE_0="safe.directory=" + REPO, GIT_CONFIG_KEY_0="safe.directory"))
        if r.returncode != 0:
            return name, "RESTORE_FAILED", r.stderr.strip()[-200:]
    r = subprocess.run([PY, os.path.join(os.path.dirname(os.path.abspath(__file__)), "install_tikz.py"), REPO, name], capture_output=True, text=True,
                       env=dict(os.environ, PYTHONIOENCODING="utf-8"), cwd=os.path.dirname(os.path.abspath(__file__)))
    out = (r.stdout + r.stderr)
    if r.returncode != 0:
        if os.path.exists(tex):                       # a stale source of an earlier run must not stay
            os.remove(tex)
        tail = [ln for ln in out.splitlines() if ln.strip()][-1:] or ["(no output)"]
        return name, "NOT_INSTALLED", tail[0][:150]
    unus = [ln.strip() for ln in out.splitlines() if "unusual words" in ln]
    return name, "INSTALLED", (unus[0] if unus else "")


names = [ln.strip() for ln in open(LIST) if ln.strip()]
res = []
with cf.ThreadPoolExecutor(WORKERS) as ex:
    for name, st, note in ex.map(one, names):
        res.append((name, st, note))
        print("%-18s %-13s %s" % (name, st, note), flush=True)
n_ok = sum(1 for r in res if r[1] == "INSTALLED")
print("REINSTALL installed=%d not=%d of %d" % (n_ok, len(res) - n_ok, len(res)))
