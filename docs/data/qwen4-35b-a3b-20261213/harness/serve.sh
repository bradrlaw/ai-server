#!/usr/bin/env bash
# serve.sh <ctx> [extra llama-server args...]  -> 127.0.0.1:8095 on idx2
CTX=${1:-131072}; shift || true
M=/srv/ai/models/qwen4-35b-a3b
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=2
exec /srv/ai/src/llama.cpp-qwen4/build/bin/llama-server \
  --model $M/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf \
  --mmproj $M/mmproj-F16.gguf --no-mmproj-offload --image-max-tokens 1024 \
  --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU \
  --ctx-size $CTX --cache-type-k q8_0 --cache-type-v q8_0 --parallel 1 \
  --batch-size 2048 --ubatch-size 2048 \
  --host 127.0.0.1 --port 8095 --n-gpu-layers 999 --flash-attn on --cont-batching --jinja --metrics \
  --alias qwen4 "$@"
