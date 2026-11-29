"""pbatch.py <out> <workers> <png...> : run tikzbuild.process on many figures in parallel; one -q line each."""
import sys, os, time, traceback
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # the tools live next to this file
from multiprocessing import Pool


def one(path):
    import io, contextlib
    import tikzbuild as T
    t0 = time.time()
    name = os.path.basename(os.path.dirname(path)) + "/" + os.path.basename(path)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            fig, nodes, rep, ok = T.process(path, verbose=False)
        prims = {}
        for p in fig.prims:
            k = p.get("t") or p.get("kind")
            prims[k] = prims.get(k, 0) + 1
        fill = min([c["thick_iou"] for c in rep["colours"] if c["thick_px"] > 200] or [1.0])
        lab = rep["labels"]
        evid = len([1 for i, r in enumerate(lab) if i < len(fig.labels) and not T.label_ok(r)
                    and T.label_support(r, fig.labels[i])[0]])
        line = "%-28s %5dx%-4d u=%.4f %s ncol=%d fillIoU=%.3f inkIoU=%.3f labels=%d evid=%d minIoU=%.2f (%d check) RESULT=%s %3ds %s" % (
            name, fig.W, fig.H, fig.unit, prims, len(fig.cen), fill, rep["ink"]["iou"], len(lab), evid,
            min([r["iou"] for r in lab] or [1.0]), len(rep["bad"]), "OK" if ok else "REVIEW", time.time() - t0,
            "" if ok else " ".join(str(b) for b in rep["bad"][:4]))
    except Exception as e:                                   # keep going: report the failure
        line = "%-28s FAILED: %s: %s" % (name, type(e).__name__, e)
        traceback.print_exc(file=sys.stderr)
    return line


if __name__ == "__main__":
    out, workers = sys.argv[1], int(sys.argv[2])
    paths = sys.argv[3:]
    with Pool(workers) as pool, open(out, "w") as f:
        for line in pool.imap(one, paths):
            f.write(line + "\n")
            f.flush()
    open(out, "a").write("BATCH_DONE\n")
