"""gpbatch.py <out> <workers> <png...> : run gridtab.process on many grid-like bitmaps in parallel; one line each.

The line carries the verification numbers (rules found, fills matched, text position / re-read counts,
ink overlap) and the first problem, so a batch can be triaged without opening the verbose reports.
"""
import sys, os, time, traceback
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # the tools live next to this file
from multiprocessing import Pool


def one(path):
    import io, contextlib
    import gridtab as G
    t0 = time.time()
    name = os.path.basename(os.path.dirname(os.path.dirname(path))) + "/" + os.path.basename(path)[:-4]
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            t, st = G.process(path, verbose=False)
        r = getattr(t, "rep", None)
        prob = "; ".join(t.problems)[:150]
        line = "%-18s %-11s %5dx%-5d %s" % (name, st, t.W, t.H, (
            "grid %dx%d cells %d texts %d rules %d/%d extra %d fills %d/%d pos %d/%d ocr %d/%d ink %.3f %s" % (
                t.n, t.m, len(t.comps), len(t.nodes), r["rules"], r["rules_n"], len([b for b in t.bad if b.startswith("extra")]), r["fills"], len(t.comps),
                r["texts"], len(t.nodes), r["text_ocr"], len(t.nodes), r["ink_iou"], prob) if r else prob))
    except Exception as e:                                   # keep going: report the failure
        line = "%-18s FAILED: %s: %s" % (name, type(e).__name__, str(e)[:150])
        traceback.print_exc(file=sys.stderr)
    return line + " %4ds" % (time.time() - t0)


if __name__ == "__main__":
    out, workers = sys.argv[1], int(sys.argv[2])
    paths = sys.argv[3:]
    with Pool(workers) as pool, open(out, "w") as f:
        for line in pool.imap(one, paths):
            f.write(line + "\n")
            f.flush()
    open(out, "a").write("GPBATCH_DONE\n")
