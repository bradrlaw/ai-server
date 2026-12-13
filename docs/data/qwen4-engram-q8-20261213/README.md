# Qwen4-35B-A3B engram precision A/B (2026-12-13)

Same UD-Q4_K_XL weights and production `qwen4` slot flags (b13237, idx2, 192K, MTP). Only the
per-layer n-gram table ("engram", `per_layer_token_embd`, kept in host RAM) changes:

- **A:** the bundled IQ4_NL engram (11.5 GB, `-00002-of-00002.gguf`).
- **B:** the Q8_0 engram (21.8 GB), loaded with `--ple engram/Qwen4-35B-A3B-engram-Q8_0.gguf_file`.
- **Ref:** the lossless BF16 engram (41 GB). It was downloaded for the check, then deleted.

## Files
- `harness/run.sh`: perplexity and KLD (A against B), then server ABBA runs (`bench.py`) and the
  tool suite.
- `harness/ref.sh`: KLD of A and of B against the BF16 engram.
- `harness/guard.sh` keeps idx2 free of llama-swap models during the window.
- `ppl-*.txt`, `ref-*.txt`, `ctl-A2.txt`: llama-perplexity outputs on wikitext-2, `-c 4096 --chunks 16`
  (32,768 scored tokens).
  - `ctl-A2.txt` is the control: A against A.
- `results.jsonl` holds the server probes: decode at 512 tokens, the median of 3 runs with thinking
  off; prefill at 7K, 31K and 95K tokens; vision; RSS; VRAM.

## Results

| | A: IQ4_NL engram | B: Q8_0 engram |
|---|---|---|
| KLD vs BF16 engram (mean / 99%) | 0.0180 / 0.192 | **0.0120 / 0.122** |
| Same top token vs BF16 engram | 94.5% | **95.7%** |
| Wikitext PPL (BF16 engram: 6.651) | 6.644 | 6.646 |
| Decode, code / prose (t/s, ABBA mean) | 117.9 / 97.4 | 114.9 / 100.0 |
| Prefill, 7K / 31K / 95K (t/s) | 2597 / 2295 / 1552 | 2589 / 2289 / 1552 |
| VRAM idx2 / server RSS | 30,902 MiB / 8.4 GB | 30,902 MiB / 16.0 GB |
| Tool suite (private server; slot after adoption) | 28/30 | 29/30; 30/30 |

- **Divergence between A and B:** KLD 0.0181, same top token 94.8%.
- **Control (A against A):** KLD 0.000000, same top token 100%, so the runs are deterministic.
- **Possible floor:** B still sits 0.012 from the BF16 engram although its table RMSE is only 0.5%. Part
  of that may come from each table type taking a different calculation path, so the real gain may be a
  bit smaller than the 33% shown. Unsloth's whole-model figure is about 6% lower KLD against full BF16.
