import torch
import os
#os.environ['DIFFSYNTH_DOWNLOAD_SOURCE'] = "HuggingFace"
#os.environ['MODELSCOPE_ENDPOINT'] = 'https://modelscope.ai'
os.environ["DIFFSYNTH_SKIP_DOWNLOAD"] = "True"
from PIL import Image
from diffsynth.utils.data import save_video, VideoData
from diffsynth.pipelines.wan_video import WanVideoPipeline, ModelConfig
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
    pipe = WanVideoPipeline.from_pretrained(
        torch_dtype=torch.bfloat16,
        device="cuda",
        model_configs=[
            ModelConfig(model_id="Wan-AI/Wan2.1-T2V-1.3B", origin_file_pattern="diffusion_pytorch_model*.safetensors", **vram_config),
            ModelConfig(model_id="Wan-AI/Wan2.1-T2V-1.3B", origin_file_pattern="models_t5_umt5-xxl-enc-bf16.pth", **vram_config),
            ModelConfig(model_id="Wan-AI/Wan2.1-T2V-1.3B", origin_file_pattern="Wan2.1_VAE.pth", **vram_config),
        ],
        tokenizer_config=ModelConfig(model_id="Wan-AI/Wan2.1-T2V-1.3B", origin_file_pattern="google/umt5-xxl/"),
        vram_limit=torch.cuda.mem_get_info("cuda")[1] / (1024 ** 3) - 2,
    )
    pipe.load_lora(pipe.dit, './loras/loras_accelerators/Wan21_CausVid_bidirect2_T2V_1_3B_lora_rank32.safetensors', alpha=1.0)

    # Text-to-video
    video = pipe(
        prompt = prompt,
        seed=0, tiled=True, num_inference_steps=8, cfg_scale=1.0
    )
    save_video(video, f"{output}.mp4", fps=16, quality=5)

if __name__ == '__main__':
    main()
