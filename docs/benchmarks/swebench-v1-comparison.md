# Real Bug-Fix Benchmark (`SWE-bench/SWE-bench_Verified`, 15 PRs)

**Dataset:** `datasets/manifests/swebench-v1.json` (15 single-file real GitHub bug-fix patches from `SWE-bench/SWE-bench_Verified`, inverted into bug-introducing PR diffs).

Unlike `ronantakizawa/github-codereview` (which mixes real bugs with `nit` comments, doc comments, and IDE tips), every case in `SWE-bench_Verified` is a **proven, test-verified real-world bug**.

---

## Side-by-Side Comparison

| Provider / Model | Completed / Failed | TP / FP / FN / Needs Adj | Precision | Strict Recall | Line-Match Recall | F1 Score | Tokens (In / Out) | Latency (p50 / p95 ms) |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| **Gemini `gemini-3.5-flash-lite`** | **15 / 0** | **8 / 1 / 3 / 4** | **88.89%** | 72.73% | **80.00%** | **80.00%** | 11,452 / **3,473** | 2,521.0 / **3,634.9** |
| **Groq `gpt-oss-120b`** | 14 / 1 | 10 / 3 / 3 / 2 | 76.92% | **76.92%** | **80.00%** | 76.92% | 10,424 / 9,024 | **1,979.0** / 14,873.2 |

---

## Key Takeaways

1. **Both models hit 80.00% Line-Match Recall (`12 / 15` real SWE-bench bugs caught on the exact lines).**
2. **`gemini-3.5-flash-lite` beat `gpt-oss-120b` overall on F1 (`80.00%` vs. `76.92%`) and Precision (`88.89%` vs. `76.92%`)**, with **100% completion (`15/15`)**, **2.6× fewer output tokens**, and **4× faster tail latency (`3.6s` vs. `14.9s` p95)**.
3. **Why `hf-v2` looked low while `swebench-v1` hit 80% F1:** `hf-v2` penalized the bot for ignoring `nit` formatting, doc comments, and IDE tips; on proven real bugs (`SWE-bench_Verified`), the bot's precision and recall are both ~80%–89%.
