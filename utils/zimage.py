import os
os.environ['DIFFSYNTH_DOWNLOAD_SOURCE'] = "HuggingFace"
os.environ["DIFFSYNTH_SKIP_DOWNLOAD"] = "True"
from diffsynth.pipelines.z_image import ZImagePipeline, ModelConfig
import torch
from diffsynth.core.quant import QuantizeConfig

def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('-P', '--prompt', type=str, default='A beautiful young woman ordering coffee from a barista at an italian cafe in Milan', required=False)
    parser.add_argument('-O', '--output', type=str, default='video')
    args = parser.parse_args()
    prompt=args.prompt
    output=args.output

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
    pipe = ZImagePipeline.from_pretrained(
        torch_dtype=torch.bfloat16,
        device="cuda",
        model_configs=[
            ModelConfig(model_id="Tongyi-MAI/Z-Image-Turbo", origin_file_pattern="transformer/*.safetensors", **vram_config),
            ModelConfig(model_id="Tongyi-MAI/Z-Image-Turbo", origin_file_pattern="text_encoder/*.safetensors", **vram_config),
            ModelConfig(model_id="Tongyi-MAI/Z-Image-Turbo", origin_file_pattern="vae/diffusion_pytorch_model.safetensors", **vram_config),
        ],
        tokenizer_config=ModelConfig(model_id="Tongyi-MAI/Z-Image-Turbo", origin_file_pattern="tokenizer/"),
        vram_limit=torch.cuda.mem_get_info("cuda")[1] / (1024 ** 3) - 0.5,
    )
    
    image = pipe(prompt=prompt, seed=42, rand_device="cuda", width=832, height=480)
    image.save(f"{output}.jpg")

if __name__ == '__main__':
    main()