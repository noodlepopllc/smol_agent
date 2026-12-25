import os
from pathlib import Path

os.environ['DIFFSYNTH_DOWNLOAD_SOURCE'] = "HuggingFace"
# DiffSynth defaults to ./models relative to the *current directory*, which changes with
# whatever launched this worker. Pin it from __file__ instead of cwd: this file is
# <repo>/utils/sensenova.py, so parent.parent/'models' is the repo's model store.
os.environ.setdefault('DIFFSYNTH_MODEL_BASE_PATH', str(Path(__file__).resolve().parent.parent / "models"))
#os.environ["DIFFSYNTH_SKIP_DOWNLOAD"] = "True"
from diffsynth.pipelines.sensenova_u1_image import SenseNovaU1ImagePipeline, ModelConfig
import torch
from diffsynth.core.quant import QuantizeConfig
from PIL import Image
WIDTH=832
HEIGHT=480
SEED=42

REMBG_MODEL = "isnet-general-use"
# Cosine similarity to the measured backdrop: at or above the second, the pixel is the backdrop;
# at or below the first, it is not. Between them is the anti-aliased edge. Tuned against ground
# truth in tests/check_matte.py -- loose enough that dither noise is still backdrop, tight enough
# that a subject tinted toward the backdrop stays painted.
BACKDROP_SIM_FLAT = 0.995
BACKDROP_SIM_SUBJECT = 0.94
_REMBG_SESSION = None


def _backdrop_similarity(rgb, key):
    """How much each pixel's *hue* points the same way as the backdrop's, ignoring brightness.

    Plain colour distance cannot tell a subject from a backdrop that merely varies in light: a
    DiT's "flat" backdrop arrives vignetted and dithered, and measured that way a darkened
    backdrop scores as far from magenta as navy ink does, so it comes back as an opaque blob.
    Cosine similarity is unchanged when a colour is scaled, so a shadowed or gradient backdrop
    stays as similar to itself as a flat one does, while ink -- a different colour, not just a
    darker one -- points elsewhere. Dark pixels have an unstable direction, so they are compared
    after a mild blur, and near-black pixels are called subject, which a backdrop never is.
    """
    import numpy as np
    from scipy.ndimage import uniform_filter

    smooth = uniform_filter(rgb, size=(2, 2, 1), mode="nearest")
    dot = (smooth * key).sum(axis=2)
    norm = np.linalg.norm(smooth, axis=2) * np.linalg.norm(key)
    sim = dot / np.maximum(norm, 1e-6)
    dark = smooth.mean(axis=2) < 12.0
    return np.where(dark, -1.0, sim)


def _edge_barrier(rgb, threshold=28.0):
    """Strong local contrast, which the backdrop flood-fill must not leak across.

    A dimmed backdrop has no edges in it, so the fill can walk right through a vignette -- but an
    outline drawn in the backdrop's own colour is exactly that: a hard edge enclosing artwork that
    happens to match the key. Without this, a subject painted in the chroma colour is drained from
    the outside in and the artwork loses ~90% of itself.
    """
    import numpy as np

    gx = np.abs(np.diff(rgb, axis=1, prepend=rgb[:, :1])).max(axis=2)
    gy = np.abs(np.diff(rgb, axis=0, prepend=rgb[:1])).max(axis=2)
    return np.maximum(gx, gy) > threshold


def _colour_alpha(rgb, key, lo, hi, border):
    """Key a flat backdrop by hue: 0 where the pixel is the backdrop's colour, 1 where it is not.

    `lo`/`hi` are cosine similarities, not distances: >= `hi` is backdrop, <= `lo` is subject,
    and the band between gets a partial alpha for the anti-aliased edge. Clearing is limited to
    regions that reach the frame, so artwork that happens to contain the backdrop's colour keeps
    its opacity.
    """
    import numpy as np
    from scipy import ndimage

    sim = _backdrop_similarity(rgb, key)
    alpha = np.clip((hi - sim) / (hi - lo), 0.0, 1.0)
    labels, _ = ndimage.label((sim >= hi) & ~_edge_barrier(rgb))
    touching = (set(labels[:border].ravel()) | set(labels[-border:].ravel())
                | set(labels[:, :border].ravel()) | set(labels[:, -border:].ravel()))
    touching.discard(0)
    connected = np.isin(labels, list(touching)) if touching else np.zeros(sim.shape, bool)
    alpha = np.where((~connected) & (sim >= hi), 1.0, alpha)  # key-coloured paint stays painted
    band = (alpha > 0.0) & (alpha < 1.0)
    return alpha, band, sim, connected


def _compose(rgb, alpha, key, band):
    """Pack RGB+alpha, un-premullying the edge band so no backdrop fringe survives."""
    import numpy as np
    from PIL import Image

    safe = np.maximum(alpha[..., None], 1.0 / 255.0)
    foreground = np.clip((rgb - (1.0 - alpha[..., None]) * key) / safe, 0.0, 255.0)
    foreground[~band] = rgb[~band]
    return Image.fromarray(np.dstack([foreground, alpha * 255.0]).astype(np.uint8), "RGBA")


def transparent_matte(image, lo=BACKDROP_SIM_SUBJECT, hi=BACKDROP_SIM_FLAT, border=2):
    """Give a generated asset a real alpha channel by keying its backdrop.

    This build's pipeline is a 3-channel pixel DiT, so the model can only *paint* a backdrop
    rather than emit alpha, and its edit path flattens RGBA input onto white. Prompt the asset
    onto a flat chroma colour ("isolated on a solid flat #FF00FF magenta background, uniform
    colour" keys cleanest); the key colour is measured from the frame edge here rather than
    assumed, so any flat colour works, and a matching hue *inside* the artwork stays opaque
    because only backdrop that reaches the border is keyed. Edge pixels ramp between `lo` and
    `hi` and are un-blended from the backdrop so no halo survives compositing. RGBA in, RGBA out.

    This is the fallback for matte() and its colour term. On its own it cannot tell a subject
    from a backdrop that only varies in brightness -- see _backdrop_similarity -- which is why
    matte() also asks a salience model.
    """
    import numpy as np

    if image.mode == "RGBA":
        return image
    rgb = np.asarray(image.convert("RGB")).astype(np.float64)
    alpha, band, _, _ = _colour_alpha(rgb, _backdrop_key(rgb, border), lo, hi, border)
    return _compose(rgb, alpha, _backdrop_key(rgb, border), band)


def _backdrop_key(rgb, border=2):
    """The backdrop's colour, measured from the frame rather than assumed from the prompt."""
    import numpy as np

    ring = np.concatenate([
        rgb[:border].reshape(-1, 3), rgb[-border:].reshape(-1, 3),
        rgb[:, :border].reshape(-1, 3), rgb[:, -border:].reshape(-1, 3),
    ])
    return np.median(ring, axis=0)


def matte(image, model=REMBG_MODEL, lo=BACKDROP_SIM_SUBJECT, hi=BACKDROP_SIM_FLAT,
          border=2, fg_certain=0.50, bg_certain=0.30, protect=0.06):
    """Cut a generated asset out of its backdrop: a hue key plus rembg's salience.

    Neither signal is enough by itself, measured against ground truth:

    * keying alone leaves the backdrop's tint in the kept pixels -- 27% of a thin-stroke icon,
      ~7% of a real render -- and a backdrop that merely darkens reads as subject and comes back
      as an opaque blob (IoU 0.65 on a shadowed plate);
    * rembg alone fixes both of those (IoU 0.98) but *deletes sparse line art*: it kept 5.4% of
      a 1-2px outline icon, 0.1% with u2net, because a salience model reads thin drawing as
      background.

    So each decides only what it is reliable about, and the colour of a pixel says which of them
    has jurisdiction. The hue key is primary: a colour the backdrop does not have is subject, a
    colour it does have is backdrop. rembg may then overrule that verdict for pixels it is
    confident are subject (they become opaque), and for pixels it is confident are backdrop -- but
    only if they are *not* the backdrop's own colour and nothing it considers subject is nearby.
    That qualifier is what keeps line art: a 2px outline reads as background to the model and as
    ink to the key, exactly like a prop standing in the scene, and the only thing telling them
    apart is that the outline touches artwork while the prop does not. Pixels that are the
    backdrop's colour are only ever cleared where the key already found backdrop reaching the
    frame, so artwork painted in the chroma colour behind an outline cannot be drained away.
    The anti-aliased band between the two verdicts keeps a partial alpha and is un-premultiplied,
    so nothing is composited with a fringe.

    `protect` is how close to something the model calls subject still counts as "touches
    artwork", as a fraction of the frame; measured against ground truth, 0.06 is where the two
    failure modes balance -- smaller erases line art, larger leaves props behind.

    Without rembg (no model, no onnxruntime, no network) this degrades to the hue key alone, so
    an asset is never left without an alpha channel.
    """
    import numpy as np

    if image.mode == "RGBA":
        return image
    rgb = np.asarray(image.convert("RGB")).astype(np.float64)
    key = _backdrop_key(rgb, border)
    alpha, _, sim, connected = _colour_alpha(rgb, key, lo, hi, border)
    ink = sim <= lo

    try:
        prob = _salience_mask(image, model)
    except Exception as exc:  # noqa: BLE001 -- no model, no onnxruntime, no network
        print(f"matte: rembg unavailable ({type(exc).__name__}: {exc}); hue key only")
        return _compose(rgb, alpha, key, (alpha > 0.0) & (alpha < 1.0))

    from scipy import ndimage

    foreground = prob >= fg_certain
    # Distance to something the model is sure is the subject. A 2px outline sits next to the
    # artwork it belongs to; an unrelated object in the scene does not, and that is the only
    # thing that tells a thin-stroke icon and a stray prop apart -- both look like "ink" to the
    # key and both look like "background" to the model.
    radius = max(16.0, protect * max(rgb.shape[:2]))
    near_subject = ndimage.distance_transform_edt(~foreground) < radius
    # Which signal has jurisdiction over this pixel's colour decides whether the model may
    # overrule the key. A pixel that is not the backdrop's colour is the key's finding, so the
    # model may only discard it when nothing it calls subject is nearby -- that is what separates
    # a 2px outline (touches artwork) from a prop in the scene (does not). A pixel that *is* the
    # backdrop's colour belongs to the key's own backdrop region, so the model only has to confirm
    # it, and cannot drain artwork painted in the chroma colour behind an outline.
    before = alpha
    alpha = np.where(foreground & (alpha < 1.0), 1.0, alpha)
    alpha = np.where((prob <= bg_certain) & ((ink & ~near_subject) | (~ink & connected)), 0.0, alpha)
    band = (alpha > 0.0) & (alpha < 1.0)
    print(f"matte: hue key + rembg/{model} -> {(alpha > 0).mean() * 100:.1f}% of the frame is subject; "
          f"salience made {(alpha > before).mean() * 100:.1f}% opaque that the key cut and "
          f"{(alpha < before).mean() * 100:.1f}% transparent that it kept")
    return _compose(rgb, alpha, key, band)


def _salience_mask(image, model):
    """rembg's foreground probability as a 0..1 float array."""
    import numpy as np
    from PIL import ImageOps
    from rembg import new_session, remove

    global _REMBG_SESSION
    if _REMBG_SESSION is None:
        _REMBG_SESSION = new_session(model)  # ~1s to load, then reused for every asset
    mask = remove(image.convert("RGB"), session=_REMBG_SESSION, only_mask=True)
    return np.asarray(ImageOps.exif_transpose(mask).convert("L"), dtype=np.float64) / 255.0

def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('-P', '--prompt', type=str, default='A beautiful young woman ordering coffee from a barista at an italian cafe in Milan', required=False)
    parser.add_argument('-O', '--output', type=str, default='image')
    parser.add_argument('-I', '--images', action='append', default=[], help='Input images')
    parser.add_argument('-W', '--width', type=int, default=WIDTH)
    parser.add_argument('-H', '--height', type=int, default=HEIGHT)
    parser.add_argument('-E', '--seed', type=int, default=SEED)
    parser.add_argument('-A', '--alpha', action='store_true', help='Cut the subject out of its backdrop into a real alpha channel (rembg salience + colour key; ask the prompt for the subject isolated on a solid flat #FF00FF magenta background)')
    args = parser.parse_args()
    prompt=args.prompt
    output=args.output

    edit_images = []

    for item in args.images:
        if isinstance(item, Image.Image):
            # Already a PIL image → use directly
            edit_images.append(item.convert("RGB"))
        elif isinstance(item, str):
            # File path → load it
            edit_images.append(Image.open(item).convert("RGB"))
        else:
            raise TypeError(f"Unsupported image type: {type(item)}")

    vram_config = {
        "offload_dtype": torch.bfloat16,
        "offload_device": "cpu",
        "onload_dtype": torch.bfloat16,
        "onload_device": "cpu",
        "preparing_dtype": torch.bfloat16,
        "preparing_device": "cpu",
        "computation_dtype": torch.bfloat16,
        "computation_device": "cuda",
        "quantize": QuantizeConfig(method="entropack_lossy_quant_int8_raw"),
    }
    steps = 8
    pipe = SenseNovaU1ImagePipeline.from_pretrained(
        torch_dtype=torch.bfloat16,
        device="cuda",
        model_configs=[
            ModelConfig(model_id="SenseNova/SenseNova-U1.6-8B-MoT", origin_file_pattern="model*.safetensors", **vram_config),
        ],
        tokenizer_config=ModelConfig(model_id="SenseNova/SenseNova-U1.6-8B-MoT", origin_file_pattern="./"),
        vram_limit=torch.cuda.mem_get_info("cuda")[1] / (1024 ** 3) - 0.5,
    )
    if steps == 4:
        pipe.load_lora(pipe.dit, ModelConfig(model_id="SenseNova/SenseNova-U1.6-8B-MoT-LoRAs", origin_file_pattern="SenseNova-U1.6-8B-MoT-LoRA-4step-v1.0.safetensors"))
    else:
        pipe.load_lora(pipe.dit, ModelConfig(model_id="SenseNova/SenseNova-U1.6-8B-MoT-LoRAs", origin_file_pattern="SenseNova-U1.6-8B-MoT-LoRA-8step-v1.0.safetensors"))

    if len(edit_images):
        image = pipe(prompt=prompt, edit_image=edit_images, seed=args.seed, height=args.height, width=args.width, num_inference_steps=steps, cfg_scale=1.0, shift=3.0)
    else:
        image = pipe(prompt=prompt, seed=args.seed, height=args.height, width=args.width, num_inference_steps=steps, cfg_scale=1.0, shift=3.0)
    if args.alpha:
        image = matte(image)
    image.save(f"{output}.png")
    print(f"saved {output}.png mode={image.mode}")

if __name__ == '__main__':
    main()