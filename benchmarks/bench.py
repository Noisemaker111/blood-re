#!/usr/bin/env python3
"""Reproducible Blood vs Python benchmark for blood-re.

Builds native-flow as a shared library (ark_flow, ark_refs) and native-inputs
as a release executable, then compares wall-clock latency and exactness against
pure-Python reference implementations on:
  1. CFG dominators + post-dominators + join (256 blocks)
  2. x86-64 RIP-relative 32-bit displacement scan (4 MiB .text, 1-byte stride)
  3. Byte-level `# header` TSV corpus scan (24 MiB, incl. process spawn)
"""

from __future__ import annotations

import ctypes
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_cmd(cmd: list[str], cwd: Path) -> None:
    subprocess.run(cmd, cwd=cwd, check=True)


def build_artifacts(build_dir: Path) -> tuple[Path, Path]:
    if shutil.which("blood") is None:
        sys.exit("error: `blood` not found on PATH")
    lib_ext = ".dylib" if sys.platform == "darwin" else ".so"
    flow_lib = build_dir / f"libnative_flow{lib_ext}"
    inputs_bin = build_dir / "native-inputs"
    run_cmd(
        ["blood", "build", "--release", "--emit", "cdylib", "-o", str(flow_lib)],
        cwd=ROOT / "native-flow",
    )
    run_cmd(
        ["blood", "build", "--release", "-o", str(inputs_bin)],
        cwd=ROOT / "native-inputs",
    )
    return flow_lib, inputs_bin


def load_flow_lib(lib_path: Path):
    lib = ctypes.CDLL(str(lib_path))
    u64_ptr = ctypes.POINTER(ctypes.c_uint64)
    u8_ptr = ctypes.POINTER(ctypes.c_uint8)
    i64_ptr = ctypes.POINTER(ctypes.c_int64)

    lib.ark_flow.argtypes = [
        ctypes.c_uint64,
        ctypes.c_uint64,
        u64_ptr,
        u64_ptr,
        u64_ptr,
        u64_ptr,
        u64_ptr,
    ]
    lib.ark_flow.restype = ctypes.c_uint64

    lib.ark_refs.argtypes = [
        u8_ptr,
        ctypes.c_uint64,
        ctypes.c_int64,
        ctypes.c_int64,
        ctypes.c_int64,
        i64_ptr,
        ctypes.c_uint64,
        i64_ptr,
        ctypes.c_uint64,
    ]
    lib.ark_refs.restype = ctypes.c_uint64
    return lib


def make_cfg(n: int, seed: int = 7) -> tuple[list[int], list[int]]:
    rng = random.Random(seed)
    succs: list[list[int]] = [[] for _ in range(n)]
    preds: list[list[int]] = [[] for _ in range(n)]
    for b in range(n - 1):
        targets = {b + 1}
        if b + 2 < n and rng.random() < 0.35:
            targets.add(min(n - 1, b + rng.randint(2, 8)))
        if b > 2 and rng.random() < 0.12:
            targets.add(rng.randint(1, b - 1))
        for t in sorted(targets):
            succs[b].append(t)
            preds[t].append(b)

    def pack(adj: list[list[int]]) -> list[int]:
        offsets = [n + 1]
        flat: list[int] = []
        for row in adj:
            flat.extend(row)
            offsets.append(n + 1 + len(flat))
        return offsets + flat

    return pack(preds), pack(succs)


def py_paths(n: int, edges: list[int], root: int) -> list[int]:
    full = (1 << n) - 1
    sets = [0] * n
    for b in range(n):
        fixed = b == root or edges[b] == edges[b + 1]
        sets[b] = (1 << b) if fixed else full
    changed = True
    while changed:
        changed = False
        for b in range(n):
            if b == root or edges[b] == edges[b + 1]:
                continue
            bits = sets[b]
            for k in range(edges[b], edges[b + 1]):
                bits &= sets[edges[k]]
            bits |= 1 << b
            if bits != sets[b]:
                sets[b] = bits
                changed = True
    return sets


def py_flow(n: int, start: int, before: list[int], after: list[int]) -> tuple[list[int], list[int], list[int]]:
    first = py_paths(n, before, start)
    last = py_paths(n, after, n)
    counts = [x.bit_count() for x in last]
    meet = [n] * n
    for b in range(n):
        cb = counts[b]
        if cb == 0:
            continue
        want = cb - 1
        found = n
        for p in range(n):
            if p != b and counts[p] == want and ((last[b] >> p) & 1):
                if found < n:
                    found = n + 1
                    break
                found = p
        meet[b] = found
    return first, last, meet


def py_scan_refs(code: bytes, first: int, data: int, held: int) -> list[tuple[int, int]]:
    limit = len(code) - 3
    end = data + held
    out: list[tuple[int, int]] = []
    mv = memoryview(code)
    for i in range(limit):
        far = int.from_bytes(mv[i : i + 4], "little", signed=True)
        at = first + i
        key = at + far
        dest = key + 4
        if data <= dest < end:
            out.append((key, at))
    return out


def py_headers_select(catalog_path: Path, corpus_path: Path, families: set[str], needle: str) -> bytes:
    raw = corpus_path.read_bytes()
    asked: set[str] = set()
    i = 0
    n = len(raw)
    while i < n:
        pos = raw.find(b"#", i)
        if pos == -1:
            break
        if (pos == 0 or raw[pos - 1] in (10, 13)) and pos + 1 < n and raw[pos + 1] == 32:
            j = pos + 2
            start = j
            while j < n and raw[j] not in (9, 10, 13):
                j += 1
            if j == n or raw[j] == 9:
                asked.add(raw[start:j].decode("utf-8"))
            i = j + 1
        else:
            i = pos + 1

    out = bytearray()
    for line in catalog_path.read_text("utf-8").splitlines():
        tab = line.find("\t")
        if tab == -1:
            continue
        fam = line[:tab]
        if fam not in families:
            continue
        rest = line[tab + 1 :]
        last = rest.find("\t")
        name = rest if last == -1 else rest[:last]
        if name in asked and (not needle or needle in name):
            out.extend(f"{fam}\t{name}\n".encode("utf-8"))
    return bytes(out)


def bench_ms(fn, iters: int) -> float:
    samples = []
    for _ in range(iters):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(samples)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="blood-re-bench-") as tmp:
        tmp_path = Path(tmp)
        flow_lib, inputs_bin = build_artifacts(tmp_path)
        lib = load_flow_lib(flow_lib)

        # 1. CFG flow (256 blocks)
        n = 256
        width = (n + 63) // 64
        before, after = make_cfg(n)
        py_first, py_last, py_meet = py_flow(n, 0, before, after)

        c_before = (ctypes.c_uint64 * len(before))(*before)
        c_after = (ctypes.c_uint64 * len(after))(*after)
        c_first = (ctypes.c_uint64 * (n * width))()
        c_last = (ctypes.c_uint64 * (n * width))()
        c_meet = (ctypes.c_uint64 * n)()

        def run_blood_flow():
            ok = lib.ark_flow(n, 0, c_before, c_after, c_first, c_last, c_meet)
            assert ok == 1

        run_blood_flow()
        for b in range(n):
            f_word = sum(c_first[b * width + j] << (64 * j) for j in range(width))
            l_word = sum(c_last[b * width + j] << (64 * j) for j in range(width))
            assert f_word == py_first[b] and l_word == py_last[b] and c_meet[b] == py_meet[b]

        py_flow_ms = bench_ms(lambda: py_flow(n, 0, before, after), iters=5)
        bl_flow_ms = bench_ms(run_blood_flow, iters=50)
        print(
            f"CFG flow ({n} blocks): Python {py_flow_ms:.2f} ms -> "
            f"Blood {bl_flow_ms:.3f} ms ({py_flow_ms / bl_flow_ms:.1f}x, exact)"
        )

        # 2. x86-64 RIP-relative scan (4 MiB .text, 1-byte stride)
        rng = random.Random(42)
        code = rng.randbytes(4 * 1024 * 1024)
        first_va = 0x140000000
        data_va = 0x141000000
        held = 0x1000000
        py_hits = py_scan_refs(code, first_va, data_va, held)

        c_code = (ctypes.c_uint8 * len(code)).from_buffer_copy(code)
        cap = len(py_hits)
        c_targets = (ctypes.c_int64 * cap)()
        c_sites = (ctypes.c_int64 * cap)()

        def run_blood_refs():
            return lib.ark_refs(c_code, len(code), first_va, data_va, held, c_targets, cap, c_sites, cap)

        bl_count = run_blood_refs()
        assert bl_count == len(py_hits)
        assert all(c_targets[i] == py_hits[i][0] and c_sites[i] == py_hits[i][1] for i in range(cap))

        py_refs_ms = bench_ms(lambda: py_scan_refs(code, first_va, data_va, held), iters=3)
        bl_refs_ms = bench_ms(run_blood_refs, iters=20)
        print(
            f"RIP-relative scan (4 MiB): Python {py_refs_ms:.2f} ms -> "
            f"Blood {bl_refs_ms:.2f} ms ({py_refs_ms / bl_refs_ms:.1f}x, {bl_count:,}/{len(py_hits):,} exact)"
        )

        # 3. Byte-level `# header` TSV corpus scan (~24 MiB)
        corpus_path = tmp_path / "corpus.tsv"
        catalog_path = tmp_path / "catalog.tsv"
        chunk = ("# func_{i}\tmeta\n" + "0123456789abcdef" * 16 + "\n")
        target_bytes = 24 * 1024 * 1024
        written = 0
        idx = 0
        with corpus_path.open("wb") as fh:
            while written < target_bytes:
                line = chunk.format(i=idx).encode("utf-8")
                fh.write(line)
                written += len(line)
                idx += 1
        with catalog_path.open("w", encoding="utf-8") as fh:
            for j in range(min(idx, 2000)):
                fam = "actor" if j % 2 == 0 else "other"
                fh.write(f"{fam}\tfunc_{j}\t0x{j:x}\n")

        py_out = py_headers_select(catalog_path, corpus_path, {"actor"}, "")

        def run_blood_inputs():
            return subprocess.run(
                [str(inputs_bin), str(catalog_path), "", "actor", "--", str(corpus_path)],
                check=True,
                stdout=subprocess.PIPE,
            ).stdout

        bl_out = run_blood_inputs()
        assert bl_out == py_out

        py_in_ms = bench_ms(lambda: py_headers_select(catalog_path, corpus_path, {"actor"}, ""), iters=5)
        bl_in_ms = bench_ms(run_blood_inputs, iters=10)
        print(
            f"Header TSV scan (24 MiB, incl. spawn): Python {py_in_ms:.2f} ms -> "
            f"Blood {bl_in_ms:.2f} ms ({py_in_ms / bl_in_ms:.1f}x, byte-exact)"
        )


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    main()
