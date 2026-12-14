## llama-bench (t/s, mean of repetitions per run; spread = run-to-run within an arm)

| slot | test | depth | A b11819 | B b13237 | Δ% | spread A | spread B | verdict |
|---|---|---:|---:|---:|---:|---:|---:|---|
| big | pp512 | 0 | 839.9 | 815.3 | -2.9 | - | - | SLOWER |
| big | tg128 | 0 | 22.6 | 23.3 | 2.9 | - | - | FASTER |
| big | pp512 | 8192 | 727.1 | 739.9 | 1.8 | - | - | FASTER |
| big | tg128 | 8192 | 21.9 | 22.4 | 2.6 | - | - | FASTER |
| chat | pp512 | 0 | 858.4 | 2474.5 | 188.3 | 3.3 | 0.0 | FASTER |
| chat | tg128 | 0 | 96.2 | 108.0 | 12.3 | 0.1 | 0.1 | FASTER |
| chat | pp512 | 8192 | 779.0 | 2166.6 | 178.1 | 1.9 | 0.2 | FASTER |
| chat | tg128 | 8192 | 91.6 | 101.5 | 10.8 | 0.0 | 0.4 | FASTER |
| coding | pp512 | 0 | 872.3 | 848.4 | -2.7 | 1.1 | 0.3 | SLOWER |
| coding | tg128 | 0 | 27.5 | 28.9 | 4.9 | 0.1 | 0.1 | FASTER |
| coding | pp512 | 8192 | 752.7 | 772.1 | 2.6 | 1.2 | 0.0 | FASTER |
| coding | tg128 | 8192 | 26.5 | 27.7 | 4.6 | 0.0 | 0.0 | FASTER |
| small | pp512 | 0 | 160.8 | 158.9 | -1.2 | 3.0 | 0.6 | noise |
| small | tg128 | 0 | 19.8 | 19.4 | -1.7 | 6.0 | 0.2 | noise |
| small | pp512 | 8192 | 121.5 | 122.4 | 0.7 | 1.2 | 0.0 | noise |
| small | tg128 | 8192 | 18.2 | 18.5 | 1.6 | 0.8 | 0.2 | FASTER |

## mtp-bench end-to-end (decode / prefill t/s; medians over the ABBA runs of each arm)

| run | nmax | prompt tok | prefill A | prefill B | Δ% | decode A | decode B | Δ% | spread A/B | accept A→B | VRAM A→B MiB | verdict (decode) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---|---|
| big-code | 0 | 595 | 568 | 515 | -9.4 | 22.3 | 22.9 | 2.7 | -/- | -→- | 33144→33140 (-4) | FASTER |
| big-code | 0 | 5100 | 1090 | 1118 | 2.5 | 21.9 | 22.4 | 2.3 | -/- | -→- | 33144→33140 (-4) | FASTER |
| big-code | 0 | 20827 | 1055 | 1176 | 11.5 | 20.6 | 21.1 | 2.4 | -/- | -→- | 33144→33140 (-4) | FASTER |
| big-code | 2 | 595 | 491 | 510 | 3.9 | 48.3 | 50.3 | 4.1 | -/- | 98.3→98.3 | 34760→34508 (-252) | FASTER |
| big-code | 2 | 5100 | 923 | 935 | 1.3 | 47.5 | 49.3 | 3.8 | -/- | 98.3→98.3 | 34760→34508 (-252) | FASTER |
| big-code | 2 | 20827 | 899 | 923 | 2.6 | 44.8 | 46.5 | 3.8 | -/- | 98.8→98.8 | 34760→34508 (-252) | FASTER |
| chat-code | 2 | 20827 | 997 | 2852 | 186.0 | 133.6 | 149.5 | 11.9 | -/- | 98.8→98.8 | 30748→30466 (-282) | FASTER |
| chat-sum | 0 | 500 | 692 | 1957 | 182.7 | 91.8 | 101.5 | 10.5 | 0.0/0.1 | -→- | 29226→29236 (+10) | FASTER |
| chat-sum | 0 | 4091 | 1327 | 3324 | 150.5 | 89.8 | 99.2 | 10.4 | 0.0/0.3 | -→- | 29352→29242 (-110) | FASTER |
| chat-sum | 0 | 16376 | 1315 | 3243 | 146.6 | 82.7 | 90.5 | 9.4 | 0.1/0.1 | -→- | 29352→29242 (-110) | FASTER |
| chat-sum | 2 | 500 | 656 | 1848 | 181.8 | 127.6 | 144.2 | 13.1 | 0.2/0.7 | 71.0→73.8 | 30496→30374 (-122) | FASTER |
| chat-sum | 2 | 4091 | 1229 | 3262 | 165.5 | 126.8 | 144.6 | 14.0 | 0.4/0.1 | 73.8→78.8 | 30748→30438 (-310) | FASTER |
| chat-sum | 2 | 16376 | 1210 | 3121 | 158.0 | 115.7 | 135.2 | 16.9 | 0.7/0.3 | 72.1→78.3 | 30748→30440 (-308) | FASTER |
| cn-sum | 0 | 499 | 435 | 1679 | 286.0 | 78.8 | 83.3 | 5.7 | -/- | -→- | 51730→51772 (+42) | FASTER |
| cn-sum | 0 | 4090 | 723 | 2538 | 250.9 | 78.6 | 82.8 | 5.3 | -/- | -→- | 52032→51784 (-248) | FASTER |
| cn-sum | 0 | 16375 | 736 | 3394 | 361.1 | 74.4 | 77.8 | 4.6 | -/- | -→- | 52036→51784 (-252) | FASTER |
| coding-code | 0 | 595 | 779 | 731 | -6.1 | 27.0 | 28.4 | 5.2 | 0.0/0.0 | -→- | 23286→23290 (+4) | FASTER |
| coding-code | 0 | 5100 | 1032 | 989 | -4.1 | 26.4 | 27.7 | 4.9 | 0.0/0.0 | -→- | 23334→23338 (+4) | FASTER |
| coding-code | 0 | 20827 | 909 | 931 | 2.4 | 24.5 | 25.6 | 4.3 | 0.0/0.4 | -→- | 23334→23338 (+4) | FASTER |
| coding-code | 3 | 595 | 678 | 729 | 7.5 | 66.8 | 70.0 | 4.6 | 0.1/0.1 | 98.4→98.4 | 24996→24610 (-386) | FASTER |
| coding-code | 3 | 5100 | 946 | 1006 | 6.3 | 64.0 | 66.9 | 4.5 | 0.0/0.0 | 96.9→96.9 | 25092→24706 (-386) | FASTER |
| coding-code | 3 | 20827 | 848 | 935 | 10.3 | 57.8 | 60.0 | 4.0 | 0.2/0.2 | 95.9→95.9 | 25092→24706 (-386) | FASTER |
| coding-sum | 3 | 500 | 656 | 698 | 6.4 | 48.2 | 50.9 | 5.5 | 0.2/0.0 | 60.7→61.0 | 24992→24606 (-386) | FASTER |
| coding-sum | 3 | 4091 | 948 | 1019 | 7.5 | 54.2 | 57.0 | 5.1 | 0.0/0.2 | 75.8→75.8 | 25092→24706 (-386) | FASTER |
| coding-sum | 3 | 16376 | 892 | 971 | 8.9 | 51.8 | 55.1 | 6.4 | 0.0/0.0 | 83.3→83.3 | 25092→24706 (-386) | FASTER |

## ctx-fit at production context (peak VRAM, MiB; gate: B within +300 of A)

| slot | A VRAM | B VRAM | Δ MiB | A prefill / decode | B prefill / decode | ok |
|---|---:|---:|---:|---|---|---|
| chat | 31892 | 31526 | -366 | 853.5 / 95.8 | 1771.7 / 112.5 | OK |
| coding | 30966 | 30580 | -386 | 390.9 / 26.5 | 500.1 / 27.5 | OK |

## KLD / PPL gate (B vs the A base logits; wikitext-2 8x2048)

**big** (A PPL 5.0808)
    chunk             PPL               ln(PPL(Q)/PPL(base))          KL Divergence              Δp RMS            Same top p
    Mean ln(PPL(Q)/PPL(base))     :  -0.000426 ±   0.000374
    Mean    KLD:   0.000010 ±   0.000005
    Maximum KLD:   0.033896
    99.0%   KLD:   0.000046
    Median  KLD:   0.000000
    Mean    Δp: -0.001 ± 0.002 %
    RMS Δp    :  0.137 ± 0.060 %
    Same top p: 99.988 ± 0.012 %
**chat** (A PPL 4.8086)
    chunk             PPL               ln(PPL(Q)/PPL(base))          KL Divergence              Δp RMS            Same top p
    Mean ln(PPL(Q)/PPL(base))     :  -0.000864 ±   0.000982
    Mean    KLD:   0.002706 ±   0.000239
    Maximum KLD:   1.661377
    99.0%   KLD:   0.031400
    Median  KLD:   0.000560
    Mean    Δp: -0.020 ± 0.020 %
    RMS Δp    :  1.766 ± 0.222 %
    Same top p: 98.069 ± 0.152 %
**coding** (A PPL 5.0663)
    chunk             PPL               ln(PPL(Q)/PPL(base))          KL Divergence              Δp RMS            Same top p
    Mean ln(PPL(Q)/PPL(base))     :   0.001082 ±   0.000867
    Mean    KLD:   0.000187 ±   0.000105
    Maximum KLD:   0.758330
    99.0%   KLD:   0.000188
    Median  KLD:   0.000001
    Mean    Δp: -0.001 ± 0.002 %
    RMS Δp    :  0.175 ± 0.030 %
    Same top p: 99.841 ± 0.044 %
**small** (A PPL 634.3132)
    chunk             PPL               ln(PPL(Q)/PPL(base))          KL Divergence              Δp RMS            Same top p
    Mean ln(PPL(Q)/PPL(base))     :   0.315902 ±   0.015823
    Mean    KLD:   0.000902 ±   0.000147
    Maximum KLD:   0.729619
    99.0%   KLD:   0.010954
    Median  KLD:   0.000015
    Mean    Δp:  0.013 ± 0.006 %
    RMS Δp    :  0.512 ± 0.078 %
    Same top p: 99.438 ± 0.083 %

