#!/usr/bin/env bash
# serve.sh A|B -> production qwen4 slot flags on 127.0.0.1:8095 (idx2). B adds the Q8_0 engram via --ple.
M=/srv/ai/models/qwen4-35b-a3b
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=2
PLE=(); [[ $1 == B ]] && PLE=(--ple $M/engram/Qwen4-35B-A3B-engram-Q8_0.gguf_file)
exec /srv/ai/src/llama.cpp/build/bin/llama-server \
  --model $M/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf "${PLE[@]}" \
  --mmproj $M/mmproj-F16.gguf --no-mmproj-offload --image-max-tokens 1024 \
  --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU \
  --ctx-size 196608 --cache-type-k q8_0 --cache-type-v q8_0 --parallel 1 \
  --batch-size 2048 --ubatch-size 2048 --spec-type draft-mtp --spec-draft-n-max 2 \
  --reasoning-effort low \
  --host 127.0.0.1 --port 8095 --n-gpu-layers 999 --flash-attn on --cont-batching --jinja --metrics \
  --media-allow-private-urls --alias qwen4 -v
