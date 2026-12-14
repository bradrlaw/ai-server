#!/bin/bash
# usage: serve.sh N CTX PARALLEL
M=/srv/ai/models/qwen4-35b-a3b
curl -s -X POST 127.0.0.1:9090/api/models/unload/small >/dev/null; sleep 2
CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=0 exec /srv/ai/src/llama.cpp/build/bin/llama-server \
 --model $M/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf \
 --ple $M/engram/Qwen4-35B-A3B-engram-Q8_0.gguf_file --mmproj $M/mmproj-F16.gguf --image-max-tokens 1024 \
 --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --n-cpu-moe $1 \
 --ctx-size $2 --parallel $3 --cache-type-k q8_0 --cache-type-v q8_0 --batch-size 2048 --ubatch-size 2048 \
 --reasoning-effort low --threads 10 --host 127.0.0.1 --port 18090 --n-gpu-layers 999 --flash-attn on --cont-batching --jinja --media-allow-private-urls
