#!/usr/bin/env bash
cd /srv/ai
CMD="llama.cpp e985837fb UD-Q4_K_XL 1xV100(idx2) ctx196608 q8_0 KV, engram CPU, MTP draft n-max 2"
E=http://127.0.0.1:8095/v1/chat/completions
for r in 1 2 3; do
 python3 scripts/eval-run.py --test dungeon-adventure-engine --model qwen4 --label qwen4-low-r$r --endpoint $E --ext py --cmd "$CMD" --extra-body '{"reasoning_effort":"low"}' 2>&1 | tail -1
done
for r in 1 2; do
 python3 scripts/eval-run.py --test dungeon-adventure-engine --model qwen4 --label qwen4-high64k-r$r --endpoint $E --ext py --cmd "$CMD" --max-tokens 64000 --timeout 3600 2>&1 | tail -1
done
echo ALLDONE
