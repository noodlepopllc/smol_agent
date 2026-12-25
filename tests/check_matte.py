"""Does alpha=True actually cut the subject out? Measured against ground truth, not by eye.

Every plate is drawn twice: as the RGB a DiT would emit, and as the exact alpha the subject
should have. Two of the plates exist because a single-signal matte provably fails on them --
rembg alone erases 50% of sparse line art, a hue key alone leaves a prop in the scene at 9.7%
speckle -- so this is the file that stops either half being "simplified" back in on its own.

Run: uv run python tests/check_matte.py       (needs rembg; ~40s, CPU only, no GPU)
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

MAGENTA = (255, 0, 255)
INK = (28, 32, 46)
PAPER = (234, 238, 245)
FAILED = []

try:
    from rembg import new_session  # noqa: F401
except ImportError:
    print("rembg not installed -- skipping matte checks")
    raise SystemExit(0)

import utils.sensenova as sn  # noqa: E402


def check(label, cond, extra=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {label}{(' -> ' + str(extra)[:150]) if extra else ''}")
    if not cond:
        FAILED.append(label)


def plate(kind):
    """The subject painted twice over: once in colour, once as the truth alpha."""
    rgb, truth = Image.new("RGB", (512, 512), MAGENTA), Image.new("L", (512, 512), 0)
    d, m = ImageDraw.Draw(rgb), ImageDraw.Draw(truth)

    def rbox(*a, **kw):
        d.rounded_rectangle(*a, **kw)
        m.rounded_rectangle(*a, fill=255)

    def box(*a, **kw):
        d.rectangle(*a, **kw)
        m.rectangle(*a, fill=255)

    def ell(*a, **kw):
        d.ellipse(*a, **kw)
        m.ellipse(*a, fill=255)

    def line(*a, **kw):
        d.line(*a, **kw)
        m.line(*a, fill=255)

    if kind == "flat_icon":
        rbox([120, 150, 390, 360], 24, fill=PAPER, outline=INK, width=8)
        for i in range(4):
            line([150, 190 + i * 40, 360, 190 + i * 40], fill=INK, width=6)
    elif kind == "line_art":  # thin strokes: a salience model reads this as background
        rbox([110, 120, 400, 380], 10, fill=PAPER, outline=INK, width=2)
        for i in range(9):
            d.rectangle([140 + i * 26, 150, 152 + i * 26, 168], outline=INK, width=1)
            m.rectangle([140 + i * 26, 150, 152 + i * 26, 168], outline=255, width=1)
        f = ImageFont.truetype("arial.ttf", 44)
        d.text((140, 250), "PUNCH CARDS", font=f, fill=INK)
        m.text((140, 250), "PUNCH CARDS", font=f, fill=255)
    elif kind == "soft_shadow":  # backdrop darkened toward the subject, still the backdrop
        sh = Image.new("L", (512, 512), 0)
        ImageDraw.Draw(sh).ellipse([140, 250, 380, 400], fill=90)
        rgb.paste(Image.new("RGB", (512, 512), (60, 20, 80)), (0, 0), sh.filter(ImageFilter.GaussianBlur(26)))
        rbox([150, 120, 370, 320], 18, fill=PAPER, outline=INK, width=7)
    elif kind == "backdrop_junk":  # something else in the scene that is not the backdrop's colour
        d.rectangle([40, 60, 180, 200], fill=(90, 130, 200))
        rbox([170, 170, 400, 400], 20, fill=PAPER, outline=INK, width=7)
    elif kind == "same_hue":  # artwork painted in the chroma colour behind its own outline
        d.rounded_rectangle([130, 150, 380, 370], 20, fill=MAGENTA, outline=(150, 0, 150), width=6)
        m.rounded_rectangle([130, 150, 380, 370], 20, fill=255)
        ell([210, 210, 300, 300], fill=PAPER, outline=INK, width=4)
    elif kind == "ai_render":  # flat subject on a backdrop that is neither flat nor clean
        rbox([130, 140, 380, 370], 20, fill=PAPER, outline=INK, width=7)
        ell([200, 200, 310, 310], fill=(250, 250, 252), outline=INK, width=5)
        a = np.asarray(rgb).astype(np.float64)
        yy, xx = np.mgrid[0:512, 0:512]
        a[:, :, 0] -= 30 * ((xx / 512) + (yy / 512)) / 2
        a += np.random.default_rng(7).normal(0, 6.0, a.shape)
        rgb.paste(Image.fromarray(np.uint8(np.clip(a, 0, 255))), (0, 0))
    return rgb, np.asarray(truth).astype(bool)


def measure(rgba, truth):
    a = np.asarray(rgba)[:, :, 3].astype(np.float64)
    rgb = np.asarray(rgba)[:, :, :3].astype(np.float64)
    got = a > 127
    halo = (got & (rgb[:, :, 0] > 105) & (rgb[:, :, 2] > 105) & (rgb[:, :, 1] < rgb[:, :, 0] - 40))
    return {
        "iou": float((got & truth).sum() / max(1, (got | truth).sum())),
        "erased": float((truth & ~got).sum() / max(1, truth.sum())),
        "speckle": float((~truth & got).sum() / max(1, (~truth).sum())),
        "halo": float(halo.sum() / max(1, got.sum())),
        "clear": float((a == 0).mean()),
        "soft": float(((a > 0) & (a < 255)).mean()),
    }


sn._REMBG_SESSION = new_session("isnet-general-use")

print("matte() against ground truth")
PLATES = {}
for kind in ("flat_icon", "line_art", "soft_shadow", "backdrop_junk", "same_hue", "ai_render"):
    rgb, truth = plate(kind)
    PLATES[kind] = (rgb, truth)
    m = measure(sn.matte(rgb), truth)
    print(f"  {kind:14} IoU={m['iou']:.3f}  erased={m['erased'] * 100:5.2f}%  speckle={m['speckle'] * 100:5.2f}%  "
          f"halo={m['halo'] * 100:5.2f}%  clear={m['clear'] * 100:5.1f}%")

def brief(m):
    return " ".join(f"{k}={m[k] * 100:.2f}%" for k in ("iou", "erased", "speckle", "halo", "clear"))


for kind, (rgb, truth) in PLATES.items():
    m = measure(sn.matte(rgb), truth)
    check(f"{kind}: subject is a real alpha cut-out", m["iou"] >= 0.93, brief(m))
    check(f"{kind}: backdrop is genuinely transparent", m["clear"] >= 0.60, brief(m))
    check(f"{kind}: no backdrop left opaque in the scene", m["speckle"] <= 0.03, brief(m))
    if kind != "same_hue":  # there the artwork itself is magenta, so "halo" is the subject
        check(f"{kind}: no chroma fringe in the kept pixels", m["halo"] <= 0.03, brief(m))

for kind, why in (("line_art", "rembg alone erases half of this plate"),
                  ("same_hue", "the flood-fill must stop at a drawn outline")):
    rgb, truth = PLATES[kind]
    check(f"{kind} survives ({why})", measure(sn.matte(rgb), truth)["erased"] <= 0.05, brief(measure(sn.matte(rgb), truth)))

rgb, truth = PLATES["ai_render"]
rgba = sn.matte(rgb)
check("output is RGBA", rgba.mode == "RGBA", rgba.mode)
check("anti-aliased edges get a partial alpha", 0.001 < measure(rgba, truth)["soft"] < 0.25,
      f"soft={measure(rgba, truth)['soft'] * 100:.2f}%")
check("already-transparent input is left alone", sn.matte(rgba) is rgba)

print("\nfallbacks")
real = sn._salience_mask
try:
    sn._salience_mask = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no onnxruntime"))
    fb = sn.matte(rgb)
    check("missing rembg still produces an alpha cut-out",
          fb.mode == "RGBA" and measure(fb, truth)["iou"] >= 0.90, brief(measure(fb, truth)))
finally:
    sn._salience_mask = real

calls = []
sn._salience_mask = lambda *a, **k: (calls.append(1), real(*a, **k))[1]
sn.matte(rgb)
check("rembg really was consulted (not a silent hue-key fallback)", calls, f"{len(calls)} calls")

print(f"\n{len(FAILED)} failed" if FAILED else "\nall matte checks passed")
raise SystemExit(1 if FAILED else 0)
