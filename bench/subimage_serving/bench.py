"""Sub-image serving: stored miniature vs cutting the region out at request time.

Reads COPIES of a project's data.db / media.db and the original image files
(read-only). See README.md for how to run it.
"""
import argparse
import io
import json
import math
import os
import platform
import random
import sqlite3
import statistics
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

from PIL import Image, ImageOps

try:
    import pyvips
except Exception:  # optional
    pyvips = None

COORD_MAX = 10000          # layout 3 box coordinates: 1/10000 of the EXIF-rotated frame
AREAS = (0.05, 0.25, 0.60)  # region area as a fraction of the image area

# Set in each worker (process pool) or once (single thread / thread pool).
CFG = {}


# ---------------------------------------------------------------------------
# Corpus
# ---------------------------------------------------------------------------

def image_types(media_db):
    con = sqlite3.connect(f'file:{media_db}?mode=ro', uri=True)
    rows = con.execute('SELECT id, name, format, width, height FROM image_types').fetchall()
    con.close()
    return [dict(id=r[0], name=r[1], format=r[2], width=r[3], height=r[4]) for r in rows]


def pick_images(data_db, n, seed):
    """n images spanning the pixel-count range: sort by pixels, cut into n strata, one random pick each."""
    con = sqlite3.connect(f'file:{data_db}?mode=ro', uri=True)
    rows = con.execute(
        'SELECT f.sha1, d.path, f.name, f.width, f.height, f.format FROM files f '
        'JOIN folders d ON d.id = f.folder_id GROUP BY f.sha1 ORDER BY f.width * f.height, f.sha1'
    ).fetchall()
    con.close()
    rows = [r for r in rows if os.path.exists(os.path.join(r[1], r[2]))]
    rng = random.Random(seed)
    out = []
    for i in range(n):
        lo, hi = len(rows) * i // n, len(rows) * (i + 1) // n
        s, path, name, w, h, fmt = rows[rng.randrange(lo, hi)]
        out.append(dict(sha1=s, path=os.path.join(path, name), w=w, h=h, format=fmt,
                        bytes=os.path.getsize(os.path.join(path, name))))
    return out


def make_box(rng, area):
    """A random box of `area` (fraction of the frame), in layout 3 coords (0..10000)."""
    aspect = math.exp(rng.uniform(math.log(0.5), math.log(2.0)))  # box w/h relative to the frame
    bw = min(1.0, math.sqrt(area * aspect))
    bh = min(1.0, area / bw)
    x0 = rng.uniform(0, 1 - bw)
    y0 = rng.uniform(0, 1 - bh)
    return tuple(round(v * COORD_MAX) for v in (x0, y0, x0 + bw, y0 + bh))


def make_tasks(images, seed):
    rng = random.Random(seed + 1)
    tasks = []
    for im in images:
        for a in AREAS:
            tasks.append(dict(sha1=im['sha1'], path=im['path'], area=a, box=make_box(rng, a)))
    return tasks


# ---------------------------------------------------------------------------
# Variants: each takes a task, returns encoded JPEG bytes
# ---------------------------------------------------------------------------

def _rel_crop(img, box):
    w, h = img.size
    x0, y0, x1, y1 = box
    return img.crop((round(x0 * w / COORD_MAX), round(y0 * h / COORD_MAX),
                     max(round(x1 * w / COORD_MAX), round(x0 * w / COORD_MAX) + 1),
                     max(round(y1 * h / COORD_MAX), round(y0 * h / COORD_MAX) + 1)))


def _encode(img):
    t = CFG['target']
    if img.mode != 'RGB':
        img = img.convert('RGB')
    img.thumbnail((t, t))  # same as processing.render: fit, never upscale
    buf = io.BytesIO()
    img.save(buf, format='jpeg')  # same as processing.render: PIL default quality (75)
    return buf.getvalue()


_tls = None


def _thread_conn():
    import threading
    global _tls
    if _tls is None:
        _tls = threading.local()
    c = getattr(_tls, 'con', None)
    if c is None:
        c = sqlite3.connect(f"file:{CFG['media_db']}?mode=ro", uri=True)
        _tls.con = c
    return c


def _thread_id():
    import threading
    return threading.get_ident()


def _blob(type_id, sha1):
    return _thread_conn().execute(
        'SELECT data FROM images WHERE type_id=? AND sha1=?', (type_id, sha1)).fetchone()[0]


def v_stored_small(t):
    """Today's /image/small: the stored 256 px miniature, bytes ready to send."""
    return _blob(CFG['small_id'], t['sha1'])


def v_pil_full(t):
    with Image.open(t['path']) as img:
        img = ImageOps.exif_transpose(img)
        return _encode(_rel_crop(img, t['box']))


def v_pil_draft(t):
    """JPEG reduced-scale DCT decode (1/2, 1/4, 1/8) at the coarsest scale that keeps
    >= target px on the region's long side."""
    with Image.open(t['path']) as img:
        W, H = img.size
        x0, y0, x1, y1 = t['box']
        # The box is in the rotated frame; the long side in px does not depend on rotation
        # once we take the max over both axes of the raw frame.
        orient = img.getexif().get(0x0112, 1)
        rw, rh = (H, W) if orient in (5, 6, 7, 8) else (W, H)
        long_px = max((x1 - x0) * rw / COORD_MAX, (y1 - y0) * rh / COORD_MAX)
        f = min(1.0, CFG['target'] / max(long_px, 1))
        if img.format in ('JPEG', 'MPO') and f < 1:
            img.draft('RGB', (math.ceil(W * f), math.ceil(H * f)))
        img = ImageOps.exif_transpose(img)
        return _encode(_rel_crop(img, t['box']))


def v_crop_large(t):
    """Crop from the stored 1024 px 'large' preview in media.db."""
    img = Image.open(io.BytesIO(_blob(CFG['large_id'], t['sha1'])))
    return _encode(_rel_crop(img, t['box']))


def v_crop_small(t):
    """Crop from the stored 256 px miniature (what opti/01 says the front does)."""
    img = Image.open(io.BytesIO(_blob(CFG['small_id'], t['sha1'])))
    return _encode(_rel_crop(img, t['box']))


def _vips(t, shrink_ok):
    tgt = CFG['target']
    opts = {}
    if shrink_ok and t['path'].lower().endswith(('.jpg', '.jpeg')):
        hdr = pyvips.Image.new_from_file(t['path'])
        W, H = hdr.width, hdr.height
        orient = hdr.get('orientation') if hdr.get_typeof('orientation') else 1
        rw, rh = (H, W) if orient in (5, 6, 7, 8) else (W, H)
        x0, y0, x1, y1 = t['box']
        long_px = max((x1 - x0) * rw / COORD_MAX, (y1 - y0) * rh / COORD_MAX)
        s = 1
        while s < 8 and long_px / (s * 2) >= tgt:
            s *= 2
        if s > 1:
            opts['shrink'] = s
    img = pyvips.Image.new_from_file(t['path'], **opts).autorot()
    w, h = img.width, img.height
    x0, y0, x1, y1 = t['box']
    l, tp = round(x0 * w / COORD_MAX), round(y0 * h / COORD_MAX)
    cw = max(round(x1 * w / COORD_MAX) - l, 1)
    ch = max(round(y1 * h / COORD_MAX) - tp, 1)
    img = img.crop(l, tp, min(cw, w - l), min(ch, h - tp))
    scale = min(1.0, tgt / max(img.width, img.height))
    if scale < 1:
        img = img.resize(scale, kernel='lanczos3')
    return img.jpegsave_buffer(Q=75, keep=0)  # keep=none: no EXIF/ICC, like PIL


def v_vips_full(t):
    return _vips(t, False)


def v_vips_shrink(t):
    return _vips(t, True)


VARIANTS = {
    'stored_small': v_stored_small,
    'pil_full': v_pil_full,
    'pil_draft': v_pil_draft,
    'crop_large': v_crop_large,
    'crop_small': v_crop_small,
    'vips_full': v_vips_full,
    'vips_shrink': v_vips_shrink,
}


def _init(cfg):
    CFG.clear()
    CFG.update(cfg)
    if pyvips is not None:
        pyvips.cache_set_max(0)  # no cross-request cache: every request decodes


def _run_one(args):
    name, t = args
    t0 = time.perf_counter()
    out = VARIANTS[name](t)
    return time.perf_counter() - t0, len(out)


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------

def stats(lat):
    s = sorted(lat)
    q = lambda p: s[min(len(s) - 1, int(round(p * (len(s) - 1))))]
    return dict(n=len(s), p50_ms=q(0.5) * 1e3, p95_ms=q(0.95) * 1e3, max_ms=s[-1] * 1e3,
                mean_ms=statistics.fmean(s) * 1e3)


def run_variant(name, tasks, mode, workers, pool):
    jobs = [(name, t) for t in tasks]
    t0 = time.perf_counter()
    if mode == 'single':
        res = [_run_one(j) for j in jobs]
    else:
        res = list(pool.map(_run_one, jobs, chunksize=1))
    wall = time.perf_counter() - t0
    lat = [r[0] for r in res]
    sizes = [r[1] for r in res]
    by_area = {}
    for t, r in zip(tasks, res):
        by_area.setdefault(t['area'], []).append(r[0])
    return dict(variant=name, mode=mode, workers=workers, wall_s=wall, **stats(lat),
                # wall time for a 100-image page = wall for these tasks scaled to 100 requests
                page100_s=wall * 100 / len(tasks),
                bytes_mean=statistics.fmean(sizes), bytes_p95=sorted(sizes)[int(0.95 * (len(sizes) - 1))],
                by_area={str(a): stats(v) for a, v in by_area.items()})


def try_purge():
    try:
        r = subprocess.run(['sudo', '-n', 'purge'], capture_output=True, timeout=60)
        return r.returncode == 0
    except Exception:
        return False


def precompute_cost(images, seed, boxes_per_image):
    """Import-time cost: decode each original once, then crop+encode `boxes_per_image` boxes."""
    rng = random.Random(seed + 2)
    t_dec = t_box = 0.0
    sizes = []
    for im in images:
        t0 = time.perf_counter()
        with Image.open(im['path']) as img:
            img = ImageOps.exif_transpose(img).convert('RGB')
            img.load()
        t1 = time.perf_counter()
        for _ in range(boxes_per_image):
            sizes.append(len(_encode(_rel_crop(img, make_box(rng, rng.choice(AREAS))))))
        t_box += time.perf_counter() - t1
        t_dec += t1 - t0
    n = len(images)
    return dict(decode_ms_per_image=t_dec / n * 1e3,
                crop_encode_ms_per_box=t_box / (n * boxes_per_image) * 1e3,
                bytes_per_box=statistics.fmean(sizes))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True, help='folder with COPIES of data.db and media.db')
    ap.add_argument('--n', type=int, default=100)
    ap.add_argument('--seed', type=int, default=42)
    ap.add_argument('--workers', type=int, default=os.cpu_count())
    ap.add_argument('--variants', default=','.join(VARIANTS))
    ap.add_argument('--out', default=os.path.join(os.path.dirname(__file__), 'results'))
    ap.add_argument('--project-images', type=int, default=None,
                    help='image count for the precompute estimate (default: all in data.db)')
    ap.add_argument('--boxes-per-image', type=int, default=10)
    args = ap.parse_args()

    data_db, media_db = os.path.join(args.db, 'data.db'), os.path.join(args.db, 'media.db')
    types = image_types(media_db)
    small = min((t for t in types if t['width']), key=lambda t: t['width'])
    large = max((t for t in types if t['width']), key=lambda t: t['width'])
    cfg = dict(media_db=media_db, small_id=small['id'], large_id=large['id'], target=small['width'])
    _init(cfg)

    images = pick_images(data_db, args.n, args.seed)
    tasks = make_tasks(images, args.seed)
    variants = [v for v in args.variants.split(',') if v and (pyvips or not v.startswith('vips'))]

    machine = dict(cpu=subprocess.run(['sysctl', '-n', 'machdep.cpu.brand_string'],
                                      capture_output=True, text=True).stdout.strip() or platform.processor(),
                   cores=os.cpu_count(), python=sys.version.split()[0], pillow=Image.__version__,
                   vips=('%d.%d' % (pyvips.version(0), pyvips.version(1))) if pyvips else None)
    corpus = dict(n=len(images), formats=sorted({i['format'] for i in images}),
                  min_wh=min((i['w'], i['h']) for i in images), max_wh=max((i['w'], i['h']) for i in images),
                  mpix_p50=statistics.median(i['w'] * i['h'] / 1e6 for i in images),
                  file_mb_mean=statistics.fmean(i['bytes'] for i in images) / 1e6,
                  types=types)
    print(json.dumps(dict(machine=machine, corpus=corpus), indent=1), flush=True)

    results = []
    # Cold: first touch, after purge if sudo allows it. Only pil_full and pil_draft read originals.
    purged = try_purge()
    for name in ('pil_draft',):
        if name in variants:
            r = run_variant(name, tasks, 'single', 1, None)
            r['cache'] = 'cold (purge)' if purged else 'first-touch (no purge)'
            results.append(r)
            print(name, r['cache'], round(r['p50_ms'], 1), flush=True)

    # Warm: one untimed pass over everything first.
    for name in variants:
        for t in tasks:
            VARIANTS[name](t)

    small_tasks = [t for t in tasks if t['area'] == AREAS[0]]  # one per image
    with ThreadPoolExecutor(args.workers, initializer=_init, initargs=(cfg,)) as tp, \
            ProcessPoolExecutor(args.workers, initializer=_init, initargs=(cfg,)) as pp:
        list(pp.map(_run_one, [(v, t) for v in variants for t in tasks[:args.workers * 2]]))  # spin up
        for name in variants:
            ts = small_tasks if name == 'stored_small' else tasks
            for mode, pool, w in (('single', None, 1), ('threads', tp, args.workers),
                                  ('processes', pp, args.workers)):
                r = run_variant(name, ts, mode, w, pool)
                r['cache'] = 'warm'
                results.append(r)
                print(name, mode, 'p50 %.2f ms  p95 %.2f  page100 %.3f s' %
                      (r['p50_ms'], r['p95_ms'], r['page100_s']), flush=True)

    con = sqlite3.connect(f'file:{data_db}?mode=ro', uri=True)
    n_proj = args.project_images or con.execute('SELECT COUNT(DISTINCT sha1) FROM files').fetchone()[0]
    con.close()
    pc = precompute_cost(images, args.seed, args.boxes_per_image)
    nb = n_proj * args.boxes_per_image
    pc.update(project_images=n_proj, boxes=nb,
              total_cpu_s=(pc['decode_ms_per_image'] * n_proj + pc['crop_encode_ms_per_box'] * nb) / 1e3,
              extra_cpu_s_if_done_during_import=pc['crop_encode_ms_per_box'] * nb / 1e3,
              total_mb=pc['bytes_per_box'] * nb / 1e6)
    print(json.dumps(pc, indent=1))

    os.makedirs(args.out, exist_ok=True)
    out = dict(machine=machine, corpus=corpus, images=images, results=results, precompute=pc,
               purged=purged, seed=args.seed)
    with open(os.path.join(args.out, 'results.json'), 'w') as f:
        json.dump(out, f, indent=1)
    with open(os.path.join(args.out, 'results.md'), 'w') as f:
        f.write(report(out))
    print(report(out))


def report(o):
    m, c, pc = o['machine'], o['corpus'], o['precompute']
    L = [f"Machine: {m['cpu']}, {m['cores']} cores, Python {m['python']}, Pillow {m['pillow']}, libvips {m['vips']}",
         f"Corpus: {c['n']} images (seed {o['seed']}), formats {c['formats']}, "
         f"{c['min_wh'][0]}x{c['min_wh'][1]} .. {c['max_wh'][0]}x{c['max_wh'][1]}, "
         f"median {c['mpix_p50']:.1f} Mpx, mean file {c['file_mb_mean']:.2f} MB",
         "Target: fit in 256x256, JPEG q75 (same as the stored 'small' type). "
         "Per-request times; 'page 100' = wall time for 100 requests.", "",
         "| variant | cache | mode | p50 ms | p95 ms | max ms | page 100 (s) | out bytes mean | p50 ms by area 5/25/60% |",
         "|---|---|---|---:|---:|---:|---:|---:|---|"]
    for r in o['results']:
        ba = '/'.join('%.1f' % r['by_area'][k]['p50_ms'] for k in sorted(r['by_area'], key=float))
        L.append(f"| {r['variant']} | {r['cache']} | {r['mode']} x{r['workers']} | {r['p50_ms']:.2f} | "
                 f"{r['p95_ms']:.2f} | {r['max_ms']:.1f} | {r['page100_s']:.3f} | {r['bytes_mean']:.0f} | {ba} |")
    L += ["", f"Precompute ({pc['boxes']} boxes = {pc['project_images']} images x 10, single thread): "
          f"decode {pc['decode_ms_per_image']:.1f} ms/image + crop/encode {pc['crop_encode_ms_per_box']:.2f} ms/box, "
          f"{pc['bytes_per_box'] / 1e3:.1f} KB/box -> {pc['total_cpu_s']:.0f} CPU-s standalone "
          f"({pc['extra_cpu_s_if_done_during_import']:.0f} CPU-s extra if done while import already has the image decoded), "
          f"{pc['total_mb']:.0f} MB in media.db", ""]
    return '\n'.join(L)


if __name__ == '__main__':
    main()
