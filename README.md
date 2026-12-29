# blood-re

Pure [Blood](https://github.com/anomalyco/blood) reverse-engineering kernels extracted from [OpenARK](https://github.com/Noisemaker111/OpenARK) (`stock-answers/`), with zero C or Rust dependencies.

## Packages

| Package | Exports / Entry | Purpose |
|---|---|---|
| [`native-flow/`](native-flow/) | `@export("ark_flow")`, `@export("ark_refs")` | Bitset CFG dominators, post-dominators, and immediate post-dominator (`meet`) computation, plus 1-byte-stride x86-64 RIP-relative 32-bit displacement scanning into a target data range. |
| [`native-inputs/`](native-inputs/) | `native_inputs.main` | Byte-level `# header` scanner over large TSV corpora that filters matching `(family, name)` entries without decoding payload lines. |

## Benchmarks (Blood vs Python)

| Workload | Python | Blood | Speedup | Correctness |
|---|---:|---:|---:|---|
| CFG dominators + post-dominators + join (256 blocks) | 14.26 ms | 0.143 ms | **99.5×** | bit-exact |
| x86-64 RIP-relative ref scan (4 MiB `.text`, 1-byte stride) | 470.47 ms | 2.94 ms | **160.0×** | 16,181 / 16,181 hits exact |
| Byte-level `# header` TSV corpus scan (24 MiB, incl. spawn) | 22.52 ms | 10.96 ms | **2.1×** | byte-exact |

In the production OpenARK native reader, replacing these passes yielded a **43× faster CFG pass** and **6.3× less peak RSS**.

## Quick start

```sh
# Test native-flow
cd native-flow && blood test

# Check native-inputs
cd native-inputs && blood check

# Run the reproducible benchmark suite
python3 benchmarks/bench.py
```

## License

MIT — see [LICENSE](LICENSE).
