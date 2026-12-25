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

def transparent_matte(image, lo=12.0, hi=45.0, border=2):
    """Give a generated asset a real alpha channel by keying its backdrop.

    This build's pipeline is a 3-channel pixel DiT, so the model can only *paint*
    a backdrop rather than emit alpha, and its edit path flattens RGBA input onto
    white. Prompt the asset onto a flat chroma colour ("isolated on a solid flat
    #FF00FF magenta background, uniform colour" keys cleanest) and the key colour
    is measured from the frame edge here rather than assumed, so any flat colour
    works and a
    matching hue *inside* the artwork stays opaque because only the backdrop that
    touches the border is keyed. Edge pixels ramp between `lo` and `hi` colour
    distance and are un-blended from the backdrop so no halo survives compositing.
    Anything already RGBA passes through untouched.
    """
    if image.mode == "RGBA":
        return image
    import numpy as np
    from scipy import ndimage

    rgb = np.asarray(image.convert("RGB")).astype(np.float64)
    ring = np.concatenate([
        rgb[:border].reshape(-1, 3), rgb[-border:].reshape(-1, 3),
        rgb[:, :border].reshape(-1, 3), rgb[:, -border:].reshape(-1, 3),
    ])
    key = np.median(ring, axis=0)
    distance = np.abs(rgb - key).max(axis=2)

    labels, _ = ndimage.label(distance <= lo)
    touching = set(labels[:border].ravel()) | set(labels[-border:].ravel()) | set(labels[:, :border].ravel()) | set(labels[:, -border:].ravel())
    touching.discard(0)
    background = np.isin(labels, list(touching)) if touching else np.zeros(distance.shape, bool)

    alpha = np.where(background, 0.0, 1.0)
    edge_band = ndimage.binary_dilation(background, iterations=2) & ~background
    alpha[edge_band] = np.clip((distance[edge_band] - lo) / (hi - lo), 0.0, 1.0)

    # Un-premultiply against the keyed backdrop to kill the fringe.
    safe = np.maximum(alpha[..., None], 1.0 / 255.0)
    foreground = np.clip((rgb - (1.0 - alpha[..., None]) * key) / safe, 0.0, 255.0)
    foreground[~edge_band] = rgb[~edge_band]
    return Image.fromarray(
        np.dstack([foreground, alpha * 255.0]).astype(np.uint8), "RGBA"
    )

def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('-P', '--prompt', type=str, default='A beautiful young woman ordering coffee from a barista at an italian cafe in Milan', required=False)
    parser.add_argument('-O', '--output', type=str, default='image')
    parser.add_argument('-I', '--images', action='append', default=[], help='Input images')
    parser.add_argument('-W', '--width', type=int, default=WIDTH)
    parser.add_argument('-H', '--height', type=int, default=HEIGHT)
    parser.add_argument('-E', '--seed', type=int, default=SEED)
    parser.add_argument('-A', '--alpha', action='store_true', help='Key the chroma backdrop to a real alpha channel (ask the prompt for the subject isolated on a solid flat #FF00FF magenta background)')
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
        image = transparent_matte(image)
    image.save(f"{output}.png")
    print(f"saved {output}.png mode={image.mode}")

if __name__ == '__main__':
    main()