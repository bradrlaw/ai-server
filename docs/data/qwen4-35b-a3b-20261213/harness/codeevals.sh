#!/usr/bin/env bash
cd /srv/ai
CMD="llama.cpp e985837fb UD-Q4_K_XL 1xV100(idx2) ctx196608 q8_0 KV, engram CPU (-ot per_layer_token_embd=CPU, lazy mmap), MTP draft n-max 2, effort=high(default)"
for r in 1 2 3; do
 for t in dungeon-adventure-engine:py logic-puzzle-reasoning:md local-dungeon-web:html localmind-landing-page:html localmind-landing-page-pro:html; do
  name=${t%%:*}; ext=${t##*:}
  python3 scripts/eval-run.py --test $name --model qwen4 --label qwen4-q4kxl-r$r --endpoint http://127.0.0.1:8095/v1/chat/completions --ext $ext --cmd "$CMD" 2>&1 | tail -2
 done
done
echo ALLDONE
