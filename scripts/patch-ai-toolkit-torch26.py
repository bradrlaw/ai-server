#!/usr/bin/env python3
"""Make ai-toolkit's torch.library.custom_op signatures load on torch 2.6.

Upstream ai-toolkit targets torch 2.13. On torch 2.6, `torch.library.custom_op`
rejects builtin-generic annotations such as `-> list[torch.Tensor]` ("infer_schema:
Return has unsupported type list[torch.Tensor]"); only `typing.List[...]` works. One
such op in toolkit/util/convrot_quant.py breaks the import of the whole
`extensions_built_in.diffusion_models` package (Qwen-Image, FLUX.2, Wan, ...), so
we pin torch 2.6 for the V100s (ADR-0020) and rewrite only those signatures.

Only the `def` line(s) directly under a `@torch.library.custom_op(...)` decorator are
touched: `list[` -> `typing.List[`, `tuple[` -> `typing.Tuple[`, plus `import typing`.
Idempotent. `--check` exits 1 if anything still needs patching.

Usage: patch-ai-toolkit-torch26.py [--check] [REPO]   (default /srv/ai/ai-toolkit)
"""
import pathlib
import re
import sys

ROOTS = ("toolkit", "extensions_built_in", "jobs")
DECORATOR = "@torch.library.custom_op"
SIG_END = re.compile(r"\)\s*(->.*)?:\s*(#.*)?$")
GENERIC = re.compile(r"(?<![\w.])(list|tuple)\[")
TYPING_NAME = {"list": "typing.List[", "tuple": "typing.Tuple["}


def patch_text(text: str) -> tuple[str, int]:
    lines = text.split("\n")
    changed = 0
    i = 0
    while i < len(lines):
        if lines[i].lstrip().startswith(DECORATOR):
            j = i + 1
            while j < len(lines) and not lines[j].lstrip().startswith("def "):
                j += 1  # skip the rest of a multi-line decorator / stacked decorators
            k = j
            while k < len(lines):
                new = GENERIC.sub(lambda m: TYPING_NAME[m.group(1)], lines[k])
                if new != lines[k]:
                    lines[k] = new
                    changed += 1
                if SIG_END.search(lines[k]):
                    break
                k += 1
            i = k
        i += 1
    out = "\n".join(lines)
    if changed and not re.search(r"^import typing$", out, re.M):
        out, n = re.subn(r"^(import torch\b.*)$", r"import typing\n\1", out, count=1, flags=re.M)
        if not n:
            raise SystemExit("no 'import torch' line to anchor 'import typing'")
    return out, changed


def main() -> int:
    args = sys.argv[1:]
    check = "--check" in args
    args = [a for a in args if a != "--check"]
    repo = pathlib.Path(args[0] if args else "/srv/ai/ai-toolkit")
    total = 0
    for root in ROOTS:
        for path in sorted((repo / root).rglob("*.py")):
            text = path.read_text()
            if DECORATOR not in text:
                continue
            new, n = patch_text(text)
            if n:
                total += n
                print(f"{'needs patch' if check else 'patched'}: {path.relative_to(repo)} ({n})")
                if not check:
                    path.write_text(new)
    print(f"{total} signature line(s) {'to patch' if check else 'patched'}")
    return 1 if check and total else 0


if __name__ == "__main__":
    sys.exit(main())
