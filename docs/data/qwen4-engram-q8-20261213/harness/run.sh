#!/usr/bin/env bash
# run.sh -> engram A/B: perplexity+KLD, then server ABBA (speed/vision/RAM) + tool suite on first A and B.
set -uo pipefail
cd "$(dirname "$0")"
M=/srv/ai/models/qwen4-35b-a3b; BIN=/srv/ai/src/llama.cpp/build/bin
WIKI=/srv/ai/src/llama.cpp/wikitext-2-raw/wiki.test.raw
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=2
log() { echo "[$(date -u +%T)] $*" | tee -a run.log; }
PPL=(-m $M/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf -f $WIKI -c 4096 --chunks 16 -b 2048 -ub 2048
     -ngl 999 -fa on -ot per_layer_token_embd=CPU)
log "ppl A (bundled IQ4_NL engram), saving logits"
$BIN/llama-perplexity "${PPL[@]}" --kl-divergence-base /srv/ai/tmp/q4-engram/A.logits > ppl-A.txt 2>&1
log "ppl B (Q8_0 engram) + KLD vs A"
$BIN/llama-perplexity "${PPL[@]}" --ple $M/engram/Qwen4-35B-A3B-engram-Q8_0.gguf_file \
  --kl-divergence-base /srv/ai/tmp/q4-engram/A.logits --kl-divergence > ppl-B.txt 2>&1
rm -f A.logits
for arm in A B B A; do
  log "server $arm start"; t0=$(date +%s)
  ./serve.sh $arm > srv-$arm-$(date +%H%M%S).log 2>&1 & SP=$!
  until curl -sf 127.0.0.1:8095/health >/dev/null; do sleep 2; kill -0 $SP 2>/dev/null || { log "server $arm died"; break; }; done
  log "server $arm ready in $(( $(date +%s) - t0 )) s"
  python3 bench.py $arm >> run.log 2>&1
  if [[ ! -f tc-$arm.json ]]; then python3 toolcall-suite.py --models qwen4 --repeat 2 --out tc-$arm.json 2>&1 | tail -2 >> run.log; fi
  kill $SP; wait $SP 2>/dev/null; sleep 5
done
log "done"
