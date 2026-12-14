#!/usr/bin/env bash
# ref.sh -> KLD of A (bundled IQ4_NL engram) and B (Q8_0 engram) vs the lossless BF16 engram (same UD-Q4_K_XL weights).
set -uo pipefail
cd "$(dirname "$0")"
M=/srv/ai/models/qwen4-35b-a3b; BIN=/srv/ai/src/llama.cpp/build/bin; E=$M/engram
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=2
PPL=(-m $M/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf -f /srv/ai/src/llama.cpp/wikitext-2-raw/wiki.test.raw
     -c 4096 --chunks 16 -b 2048 -ub 2048 -ngl 999 -fa on -ot per_layer_token_embd=CPU)
log() { echo "[$(date -u +%T)] $*" | tee -a ref.log; }
log "ref: BF16 engram, saving logits"
$BIN/llama-perplexity "${PPL[@]}" --ple $E/Qwen4-35B-A3B-engram-BF16.gguf_file --kl-divergence-base REF.logits > ref-BF16.txt 2>&1
log "A (bundled IQ4_NL) vs ref"
$BIN/llama-perplexity "${PPL[@]}" --kl-divergence-base REF.logits --kl-divergence > ref-A.txt 2>&1
log "B (Q8_0) vs ref"
$BIN/llama-perplexity "${PPL[@]}" --ple $E/Qwen4-35B-A3B-engram-Q8_0.gguf_file --kl-divergence-base REF.logits --kl-divergence > ref-B.txt 2>&1
rm -f REF.logits
for f in ref-A.txt ref-B.txt; do echo "== $f"; grep -E "Mean PPL\(Q\)|Mean    KLD|99.0%   KLD|Same top|Mean ln" $f; done | tee -a ref.log
log done
