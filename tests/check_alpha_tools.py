"""Do the two alpha paths do what their measurements promised?

`generate_icon` must prompt for exactly two colours and key them hard without ever asking the
salience model -- rembg deletes 59.7% of a two-colour icon, all of it thin outline.
`generate_media(alpha=True)` must promise exactly one backdrop, pick white for photographic
subjects and chroma for white ones, and hand the result to the matte that matches. Both must
report what the matte measured, because a render that lied about its field has to be visible.

Run: python tests/check_alpha_tools.py   (~25s, no GPU; the salience model is stubbed wherever a
synthetic plate would otherwise make its answer a coin flip)
"""
import asyncio
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

TMP = Path(tempfile.mkdtemp(prefix="alpha_tools_"))
os.environ["SMOL_ARTIFACT_ROOT"] = str(TMP)
spec = importlib.util.spec_from_file_location("diffsynth_server", REPO / "diffsynth-media-generator" / "server.py")
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
server.LOG_FILE = TMP / "worker.log"

import utils.sensenova as sn  # noqa: E402

MAGENTA = np.array([255.0, 0.0, 255.0])
INK = np.array([28.0, 32.0, 46.0])
WHITE = np.array([255.0, 255.0, 255.0])
BODY = np.array([70.0, 40.0, 30.0])
FAILED = []
model_calls: list[str] = []
PROB: dict[str, np.ndarray | None] = {"prob": None}  # what the stubbed salience model answers


def spy_model(image, model=sn.REMBG_MODEL):
    model_calls.append(model)
    if PROB["prob"] is not None:
        return PROB["prob"]
    return (np.asarray(image.convert("RGB")).mean(axis=2) < 128).astype(float)


sn._salience_mask = spy_model


def check(label, cond, extra=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {label}{(' -> ' + str(extra)[:170]) if extra else ''}")
    if not cond:
        FAILED.append(label)


def iou(alpha, truth):
    a = (alpha > 127).astype(np.uint8)
    t = (truth > 127).astype(np.uint8) if truth.dtype != np.uint8 else truth
    return float(((a == 1) & (t == 1)).sum()) / max(float(((a == 1) | (t == 1)).sum()), 1)


def two_colour(art=INK, field=MAGENTA, wobble=0.0, seed=0):
    """Two flat colours, a block and a 3px stroke -- the stroke is what a model erases."""
    rng = np.random.default_rng(seed)
    rgb = np.zeros((320, 320, 3)) + field
    rgb[90:230, 90:230] = art
    rgb[140:143, 60:260] = art
    if wobble:
        rgb = np.clip(rgb + rng.normal(0, wobble, rgb.shape), 0, 255)
    truth = (np.abs(rgb - field).sum(axis=2) > 30).astype(np.uint8)
    return Image.fromarray(rgb.astype(np.uint8), "RGB"), truth


print("flat_matte: two-colour art, keyed exactly")
img, truth = two_colour()
out, facts = sn.flat_matte(img)
check("flat_matte returns RGBA", out.mode == "RGBA", out.mode)
check("the cut matches the truth", iou(np.array(out)[..., 3], truth) >= 0.99,
      f"iou={iou(np.array(out)[..., 3], truth):.4f}")
stroke = (np.array(out)[..., 3][141, 60:260] == 255).mean()
check("the thin stroke survives", stroke > 0.99, stroke)
check("no salience model was consulted", not model_calls, model_calls[:2])
soft = float(((np.array(out)[..., 3] > 2) & (np.array(out)[..., 3] < 253)).mean())
check("the edge is hard, not a ghost halo", soft < 0.005, f"soft={soft * 100:.3f}%")
model_calls.clear()

noisy, truth_n = two_colour(wobble=2.0, seed=3)
out2, facts2 = sn.flat_matte(noisy)
check("a dithered field still keys", iou(np.array(out2)[..., 3], truth_n) >= 0.97,
      f"iou={iou(np.array(out2)[..., 3], truth_n):.4f} spread={facts2['backdrop_spread']}")
check("facts describe the field and its spread",
      facts2["backdrop_spread"] > 0 and facts2["colours"] > 2, facts2)

pale = two_colour(art=np.array([220.0, 10.0, 220.0]))[0]
out3, facts3 = sn.flat_matte(pale)
check("art close to the field colour is reported, not silently holed",
      facts3["subject_near_backdrop"] > 0.5, facts3)

# What the model actually delivered on a real two-colour request: a pink field, not #FF00FF.
tinted, truth_t = two_colour(field=np.array([223.0, 33.0, 152.0]))
out3b, facts3b = sn.flat_matte(tinted)
check("a tinted field is still keyed (the key is measured, not assumed)",
      iou(np.array(out3b)[..., 3], truth_t) >= 0.99, f"iou={iou(np.array(out3b)[..., 3], truth_t):.4f}")
check("and reported as off target", facts3b["backdrop_off_target"] > 60, facts3b["backdrop_off_target"])

print("white_matte: the model decides, and the white leaves the edge")
yy, xx = np.mgrid[0:320, 0:320]
disc = ((yy - 160) ** 2 + (xx - 160) ** 2) < 90 ** 2
ring = disc & ~np.roll(disc, 1, 0)
raw = np.where(disc[..., None], BODY, WHITE)
raw[ring] = BODY * 0.5 + WHITE * 0.5  # what the model actually paints across an edge
PROB["prob"] = np.where(disc, 1.0, 0.0) - 0.6 * ring  # interior sure, edge ambiguous (0.4)
out4 = sn.white_matte(Image.fromarray(np.clip(raw, 0, 255).astype(np.uint8), "RGB"))
a4 = np.array(out4)[..., 3]
band = (a4 > 2) & (a4 < 253)
check("the model was consulted", bool(model_calls), model_calls[-1:])
kept_residual = float(np.abs(np.array(out4)[..., :3][band] - BODY).mean())
raw_residual = float(np.abs(raw[ring] - BODY).mean())
check("edge pixels are un-blended off white, not left milky", band.any() and kept_residual < raw_residual * 0.5,
      f"residual={kept_residual:.1f} vs painted {raw_residual:.1f}, band={float(band.mean()) * 100:.2f}%")
check("the subject body stays opaque", float((a4[disc & ~ring] == 255).mean()) > 0.99,
      float((a4[disc & ~ring] == 255).mean()))
check("the white field is transparent", float((a4[~disc] == 0).mean()) > 0.99)
PROB["prob"] = None
model_calls.clear()


# --- the MCP surface: what the tools promise the model, and what they report back ----------
recorded: dict = {"prompt": "", "args": [], "facts": {}}


async def stub_worker(script_path, prompt, output, ctx, extra_args=None):
    """Stand in for the worker: write a PNG, and a sidecar only when a matte actually ran."""
    recorded["prompt"] = prompt
    recorded["args"] = list(extra_args or [])
    Path(output + ".png").write_bytes(b"png")
    mode = flag(recorded["args"], "--alpha-mode")
    if mode:
        Path(output + ".matte.json").write_text(json.dumps({**recorded.get("facts", {}), "mode": mode}),
                                                encoding="utf-8")


server._run_worker_process = stub_worker


class Ctx:
    async def report_progress(self, *a, **k):
        return None


def flag(args, name):
    return args[args.index(name) + 1] if name in args else None


def facts(**kw):
    base = {"mode": "flat", "backdrop": [255.0, 0.0, 255.0], "backdrop_spread": 2.2,
            "backdrop_spread_p95": 3.7, "backdrop_off_target": 1.0, "colours": 40, "subject": 0.24,
            "subject_near_backdrop": 0.0, "chroma_cast": 0.0, "soft_edge": 0.001}
    return {**base, **kw}


async def main():
    print("generate_icon")
    recorded["facts"] = facts()
    r = await server.generate_icon(subject="a stack of three books", output="assets/icon_books", ctx=Ctx())
    p = recorded["prompt"]
    check("the two-colour template follows the subject",
          p.startswith("a stack of three books,") and "exactly two colours" in p, p[:110])
    check("the icon prompt promises a flat magenta field", "#FF00FF magenta background" in p, p[-110:])
    check("the worker is told to key it flat", flag(recorded["args"], "--alpha-mode") == "flat", recorded["args"])
    check("the canvas is square", flag(recorded["args"], "-W") == flag(recorded["args"], "-H"), recorded["args"])
    check("the report carries the measured field", "spread=2.2" in r.report and "colours=40" in r.report, r.report)
    check("a clean icon raises no warning", "WARNING" not in r.report, r.report)

    await server.generate_icon(subject="a coffee cup", output="assets/icon_cup", ctx=Ctx(), size=1024)
    check("size sets a bigger square canvas",
          flag(recorded["args"], "-W") == "1024" and flag(recorded["args"], "-H") == "1024", recorded["args"])
    check("the subject's own colours are named in the prompt", "white #FFFFFF" in recorded["prompt"],
          recorded["prompt"][:130])

    recorded["facts"] = facts(colours=890)
    r3 = await server.generate_icon(subject="a messy thing", output="assets/icon_messy", ctx=Ctx())
    check("a render that ignored the two-colour prompt is flagged", "WARNING" in r3.report and "890" in r3.report,
          r3.report)
    recorded["facts"] = facts()

    print("generate_media: exactly one field, chosen for the subject")
    r4 = await server.generate_media(prompt="a woman ordering coffee at a cafe", output="assets/s", ctx=Ctx(),
                                     alpha=True)
    p4 = recorded["prompt"]
    check("a photographic subject gets the white field", "white background" in p4 and "magenta" not in p4,
          p4[-140:])
    check("the salience matte is chosen for it", flag(recorded["args"], "--alpha-mode") == "white",
          recorded["args"])
    check("the field is stated exactly once", p4.lower().count("background") == 1, p4[-140:])
    check("the report says which mode ran", "mode=white" in r4.report, r4.report)

    await server.generate_media(prompt="a white coffee cup icon", output="assets/c", ctx=Ctx(), alpha=True)
    check("a subject that is itself white keeps the chroma field",
          "magenta background" in recorded["prompt"] and "white background" not in recorded["prompt"],
          recorded["prompt"][-140:])
    check("and the hybrid matte is chosen", flag(recorded["args"], "--alpha-mode") == "chroma", recorded["args"])

    await server.generate_media(
        prompt="a workshop wall sign reading 'GPU VRAM IS THE BOTTLENECK', isolated on a solid flat "
               "#FF00FF magenta background, uniform colour, no gradient", output="assets/t", ctx=Ctx(),
        alpha=True)
    p6 = recorded["prompt"]
    check("an agent-written field is replaced, not doubled",
          p6.lower().count("background") == 1, p6[-160:])
    check("the sign's own wording survives the rewrite", "GPU VRAM IS THE BOTTLENECK" in p6, p6[-120:])

    r7 = await server.generate_media(prompt="a dark chart backdrop", output="assets/b", ctx=Ctx())
    check("alpha=False leaves the prompt alone", "background" not in recorded["prompt"], recorded["prompt"][-90:])
    check("and asks the worker for no matte", "--alpha-mode" not in recorded["args"] and r7.report == "",
          recorded["args"])

    await server.generate_media(prompt="a glass of water", output="assets/g", ctx=Ctx(), alpha=True,
                                field="chroma")
    check("an explicit field overrides the auto pick", "magenta background" in recorded["prompt"],
          recorded["prompt"][-120:])

    print("_review")
    for name, f in {"a non-flat field": facts(backdrop_spread=40),
                    "a field the model tinted": facts(backdrop=[223.0, 33.0, 152.0], backdrop_off_target=106.4),
                    "field colour inside the subject": facts(chroma_cast=0.09),
                    "subject close to the field colour": facts(subject_near_backdrop=0.22),
                    "subject merged into the field": facts(subject=0.002)}.items():
        check(f"warns when {name}", "WARNING" in server._review(f, "flat"), server._review(f, "flat")[:150])
    check("a missing sidecar is not a crash", server._review(server._read_facts(str(TMP / "nothing")), "flat") == "")

    print("\nall alpha tool checks passed" if not FAILED else f"\n{len(FAILED)} failed: {FAILED}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
