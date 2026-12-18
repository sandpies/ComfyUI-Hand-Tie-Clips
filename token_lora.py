"""H3 Token LoRA: a LoRA loader that applies LoRAs per kind of token.

MiniMax H3 is one stream: text, reference pictures, video and audio rows all go
through the same 50 blocks. A normal loader changes the weights for every row.
This loader leaves the weights alone and adds each LoRA's low-rank term only on
the rows of the kinds you give a strength to:

    y[rows] = W x[rows] + s_kind * scale * B (A x[rows])

on the four block layers H3 LoRAs train (attn.qkv_proj, attn.out_proj,
mlp.fc1, mlp.fc2). Strength 0 for a kind = those rows run the plain model.
Rows of another kind still attend to the changed rows, so a video-only LoRA
can colour the sound a little through attention; it cannot act on the audio
rows directly.

One node holds several LoRAs: slots A, B, C in the widgets and any number more
behind "Add LoRA" (kept as JSON in `extra_loras`, letters D, E, ...). Each slot
has its own strengths, block range and refiner strength; a slot can be switched
off without losing its settings (`disabled_loras`). Two nodes in a row stack as
well: they share one hook set, so every LoRA sees the others' fc1 terms before
its fc2 term, as a weight merge would.

How the rows are found on every model call:
  * the packed layout (the same PackedLayout the model builds) gives each
    row's kind;
  * qkv_proj, out_proj and fc1 are module calls, so forward hooks see them.
    A layer may be called in slices: KJNodes' Chunk FeedForward calls fc1 once
    per chunk, ComfyUI's sparse attention calls qkv_proj in 4096-row slices,
    in order, or (vsa mode) in its padded tile order. Each hooked layer keeps a
    row cursor per model call, so every slice is matched to its own rows;
  * fc2 runs inside linear_input_act (no module call). Its term is computed per
    fc1 slice down to rank width only (rows x rank), then added onto the MLP's
    output, so chunked feed-forward keeps its memory saving.

add_mode: `bf16` adds the term in the GEMM epilogue (one rounding, as a runtime
LoRA does); `fp32_stochastic` adds in fp32 and rounds to bf16 with an unbiased
random tie-break, so a term far below bf16 resolution survives on average (closer
to an fp32 weight merge), at some speed cost.
"""
from __future__ import annotations

import hashlib
import json
import re
import weakref

import torch
import torch.nn.functional as F
from comfy_api.latest import io

TAG = "HTCTokenLoRA"
TARGETS = ("attn.qkv_proj", "attn.out_proj", "mlp.fc1", "mlp.fc2")
# PackedLayout segment kind -> the strength that covers it
KIND_GROUP = {"text": "text", "video": "video",
              "cond": "ref", "ref_img": "ref",
              "audio": "audio", "cond_audio": "audio", "ref_audio": "audio"}
NONE = "None"
# append only: saved graphs store the string
OTHER_KEYS = ("skip", "A to all tokens", "B to all tokens", "A+B to all tokens",
              "C to all tokens", "A+B+C to all tokens")
_OTHER_LETTERS = ("", "A", "B", "AB", "C", "ABC")
ADD_MODES = ("bf16", "fp32_stochastic")
ADALN_MODES = ("port", "strip", "off")
_OPT_KEY = "htc_token_lora"
N_BLOCKS = 50

# an "Add LoRA" slot record (letters D, E, ...); the JS writes the same keys
EXTRA_DEFAULTS = {"lora_name": NONE, "video": 1.0, "audio": 0.0, "reference": -1.0,
                  "text": 0.0, "refiner": 0.0, "block_start": 0, "block_end": N_BLOCKS - 1,
                  "all_tokens": False}
_EXTRA_FLOATS = ("video", "audio", "reference", "text", "refiner")

# --- parsing -----------------------------------------------------------------

_PREFIXES = ("model.diffusion_model.", "diffusion_model.", "base_model.model.",
             "transformer.", "unet.")
_KOHYA = re.compile(r"^lora_unet_blocks_(\d+)_(attn_qkv_proj|attn_out_proj|mlp_fc1|mlp_fc2)\.(.+)$")
_BLOCK = re.compile(r"^diffusion_model\.blocks\.(\d+)\.(attn\.qkv_proj|attn\.out_proj|mlp\.fc1|mlp\.fc2)\.(.+)$")
_ROLE = {"lora_A.weight": "A", "lora_down.weight": "A", "lora.down.weight": "A",
         "lora_A.default.weight": "A", "lora_A": "A", "lora_down": "A",
         "lora.down": "A", "lora_A.default": "A",
         "lora_B.weight": "B", "lora_up.weight": "B", "lora.up.weight": "B",
         "lora_B.default.weight": "B", "lora_B": "B", "lora_up": "B",
         "lora.up": "B", "lora_B.default": "B",
         "alpha": "alpha"}

_PARSE_CACHE = {}
_PARSE_CACHE_MAX = 16


def canonical(key):
    m = _KOHYA.match(key)
    if m:
        tgt = m.group(2).replace("_", ".", 1)
        return f"diffusion_model.blocks.{m.group(1)}.{tgt}.{m.group(3)}"
    for p in _PREFIXES:
        if key.startswith(p):
            return "diffusion_model." + key[len(p):]
    return key


def parse(sd, dtype=torch.bfloat16):
    """-> (blocks {(i, target): (A, B, scale)}, refiner {key: t}, other {key: t})."""
    groups, rest = {}, {}
    for k, v in sd.items():
        c = canonical(k)
        m = _BLOCK.match(c)
        role = _ROLE.get(m.group(3)) if m else None
        if role is None:
            rest[c] = v
            continue
        groups.setdefault((int(m.group(1)), m.group(2)), {})[role] = (c, v)
    blocks = {}
    for key, g in groups.items():
        a, b = g.get("A"), g.get("B")
        if a is None or b is None or a[1].ndim != 2 or b[1].ndim != 2 or b[1].shape[1] != a[1].shape[0]:
            rest.update({kk: vv for kk, vv in g.values()})
            continue
        rank = int(a[1].shape[0])
        alpha = g.get("alpha")
        if alpha is not None:
            av = alpha[1].item() if hasattr(alpha[1], "item") else float(alpha[1])
            scale = float(av) / rank
        else:
            scale = 1.0
        blocks[key] = (a[1].to(dtype).contiguous(), b[1].to(dtype).contiguous(), scale)
    refiner = {k: v for k, v in rest.items() if k.startswith("diffusion_model.token_refiner.")}
    other = {k: v for k, v in rest.items() if k not in refiner}
    return blocks, refiner, other


def split_text_by_tags(segments, tags):
    """`segments` with the "text" span cut into its tag runs: words stay
    "text" (`minimax_token_tags == 1`), Qwen vision pads (tag 0, a reference
    picture's patches) become "text_vision", which no strength covers -- the
    `text` strength is for words. Unchanged when the tags do not match the
    span's length (or are absent)."""
    if tags is None or not torch.is_tensor(tags):
        return list(segments)
    t = tags.reshape(-1).tolist()
    out = []
    for a, b, kind in segments:
        if kind != "text" or len(t) != b - a:
            out.append((a, b, kind))
            continue
        start = 0
        for i in range(1, b - a + 1):
            if i == b - a or t[i] != t[start]:
                out.append((a + start, a + i, "text" if int(t[start]) == 1 else "text_vision"))
                start = i
    return out


def spans_for(segments, strengths):
    """[(start, stop, kind)] -> merged [(start, stop, s)] with s != 0."""
    out = []
    for a, b, kind in segments:
        s = float(strengths.get(KIND_GROUP.get(kind, ""), 0.0))
        if out and out[-1][1] == a and out[-1][2] == s:
            out[-1] = (out[-1][0], b, s)
        else:
            out.append((a, b, s))
    return [sp for sp in out if sp[2] != 0.0]


def _swiglu(x):
    import comfy.ops
    return comfy.ops.INPUT_ACT_EAGER["swiglu"](x)


# --- slots ---------------------------------------------------------------------

def slot_letter(index):
    """0 -> A, 25 -> Z, 26 -> AA."""
    s, n = "", index + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def parse_extra(text, available):
    """`extra_loras` JSON -> [(letter, record)] with every field checked."""
    try:
        records = json.loads(text or "[]")
    except (json.JSONDecodeError, TypeError) as e:
        raise ValueError(f"{TAG}: extra_loras is not a JSON list of LoRA slots") from e
    if not isinstance(records, list):
        raise ValueError(f"{TAG}: extra_loras is not a JSON list of LoRA slots")
    out = []
    for i, rec in enumerate(records):
        L = slot_letter(i + 3)
        if not isinstance(rec, dict) or set(rec) - set(EXTRA_DEFAULTS):
            raise ValueError(f"{TAG}: LoRA {L}: unknown slot fields {sorted(set(rec) - set(EXTRA_DEFAULTS)) if isinstance(rec, dict) else rec}")
        slot = dict(EXTRA_DEFAULTS, **rec)
        name = slot["lora_name"]
        if not isinstance(name, str) or (name != NONE and name not in available):
            raise ValueError(f"{TAG}: LoRA {L}: pick a file from models/loras or None")
        for f in _EXTRA_FLOATS:
            v = slot[f]
            lo = -1.0 if f == "reference" else -4.0
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= 4.0:
                raise ValueError(f"{TAG}: LoRA {L}: {f} must be a number from {lo:g} to 4")
        for f in ("block_start", "block_end"):
            v = slot[f]
            if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v < N_BLOCKS:
                raise ValueError(f"{TAG}: LoRA {L}: {f} must be a whole number from 0 to {N_BLOCKS - 1}")
        if not isinstance(slot["all_tokens"], bool):
            raise ValueError(f"{TAG}: LoRA {L}: all_tokens must be true or false")
        out.append((L, slot))
    return out


def parse_disabled(text, letters):
    """`disabled_loras` JSON -> set of slot letters, each one an existing slot."""
    try:
        d = json.loads(text or "[]")
    except (json.JSONDecodeError, TypeError) as e:
        raise ValueError(f"{TAG}: disabled_loras is not a JSON list of slot letters") from e
    if not isinstance(d, list) or any(not isinstance(x, str) or x not in letters for x in d):
        raise ValueError(f"{TAG}: disabled_loras names a slot that does not exist ({d})")
    return set(d)


def strengths_of(video, audio, reference, text):
    return {"video": float(video), "audio": float(audio),
            "ref": float(video) if float(reference) < 0 else float(reference),
            "text": float(text)}


# --- the per-call hook session ------------------------------------------------

class Spec:
    def __init__(self, name, blocks, strengths, block_range, file_id=""):
        self.name = name
        self.blocks = blocks          # {(i, target): (A, B, scale)} on CPU
        self.strengths = strengths    # {"video", "ref", "text", "audio"}
        self.block_range = block_range
        self.file_id = file_id        # size + mtime of the file, for the key

    def describe(self):
        st = ",".join(f"{k}={float(v):g}" for k, v in sorted(self.strengths.items()))
        return f"{self.name}|{self.file_id}|{self.block_range[0]}-{self.block_range[1]}|{st}"


_SR_CHUNK = 8192


def _round_add_(dst, lhs, B, alpha=1.0):
    """dst (bf16) <- dst + alpha * lhs @ B.t(), summed in fp32 and rounded to bf16
    with an unbiased random tie-break, row-chunked to cap temporary fp32 VRAM."""
    n = int(dst.shape[0])
    B32 = B.float().t()
    for r0 in range(0, n, _SR_CHUNK):
        r1 = min(n, r0 + _SR_CHUNK)
        acc = dst[r0:r1].float()
        acc.addmm_(lhs[r0:r1].float(), B32, alpha=alpha)
        bits = acc.view(torch.int32)
        bits.add_(torch.randint_like(bits, 0, 1 << 16))
        bits.bitwise_and_(-65536)
        dst[r0:r1].copy_(acc)


def _view_row(x, seq_len):
    """First row of `x` inside the seq_len-row tensor it is a row slice of,
    or None when `x` is not such a view (a copy or gather has no place).
    The base may be [seq_len, hidden] or any flat buffer of exactly
    seq_len * hidden elements (a kernel's output viewed to 2D)."""
    if x is None or x.dim() != 2:
        return None
    base = x._base
    if base is None:
        return None
    hid = x.shape[1]
    if x.stride(1) != 1 or x.stride(0) != hid:
        return None
    if base.numel() != seq_len * hid or not base.is_contiguous():
        return None
    off = x.storage_offset() - base.storage_offset()
    if off < 0 or off % hid:
        return None
    start = off // hid
    return start if start + x.shape[0] <= seq_len else None


class Session:
    """Forward hooks for one model call. `items`: {(i, target): [(A, B, scale, spans)]}
    already on the compute device, or `grouped` {(i, target): (A_all, B_all, span_ops, gather_spec)}
    pre-packed per run so multi-LoRA stacks read x / write out / run SwiGLU once per span.
    `gather`: the sparse-attention padded-row map (row -> source row, -1 = pad) when qkv
    is fed in vsa tile order, else None. `stochastic`: fp32 add + stochastic rounding on bf16."""

    def __init__(self, blocks, items, seq_len, gather=None, swiglu=None, stochastic=False, grouped=None):
        self.blocks = blocks
        self.items = items or {}
        self.grouped = grouped or {}
        self.seq_len = int(seq_len)
        self.gather = gather
        self.swiglu = swiglu or _swiglu
        self.stochastic = bool(stochastic)
        self.cursor = {}
        self.fc2_parts = {}
        self.mlp_cursor = {}
        self.handles = []
        self._w = {}
        self._gw = {}
        self._pad_idx = None
        self._h = {}      # block -> weakref to the tensor norm1 made (the attention input h)
        self._fp = {}     # block -> (sorted row keys, their rows, ambiguous keys) of h
        self._cat = {}    # (block, device) -> strength class per row
        self._fp_w = {}

    # rows by what they ARE: any attention node (core sparse attention, H3-SLA
    # streaming, Light/Heavy reorders, VSA pads) feeds qkv_proj rows of h, the
    # tensor this block's norm1 made and modulated in place. A view of h is
    # placed by its memory offset; a copy is matched to h's rows by content and
    # checked bit for bit. Nothing is guessed: what cannot be proven refuses.
    def _norm1_hook(self, idx):
        def hook(mod, inputs, out):
            self._fp.clear()
            if isinstance(out, torch.Tensor) and out.dim() == 2 and out.shape[0] == self.seq_len:
                self._h[idx] = weakref.ref(out)
            else:
                self._h.pop(idx, None)
            return None
        return _nocompile(hook)

    def _keys(self, t):
        """Exact 64-bit content key per row (two integer-weighted sums of the
        raw bits, no overflow, order-independent; -0 reads as +0)."""
        if t.dtype in (torch.bfloat16, torch.float16):
            bits, ib, mask = 16, torch.int16, 0xFFFF
        elif t.dtype == torch.float32:
            bits, ib, mask = 32, torch.int32, 0xFFFFFFFF
        else:
            return None
        hid = int(t.shape[1])
        wk = (hid, bits, t.device)
        w = self._fp_w.get(wk)
        if w is None:
            hi = 1 << max(8, min(31, 61 - bits - hid.bit_length()))
            g = torch.Generator().manual_seed(0x48544321 + hid)
            w = torch.randint(1, hi, (2, hid), generator=g, dtype=torch.int64).to(t.device)
            self._fp_w[wk] = w
        keys = torch.empty(t.shape[0], dtype=torch.int64, device=t.device)
        for a in range(0, t.shape[0], 2048):
            b = (t[a:a + 2048] + 0).view(ib).to(torch.int64) & mask
            keys[a:a + 2048] = (b * w[0]).sum(1) ^ ((b * w[1]).sum(1) << 1)
        return keys

    def _row_class(self, idx, device):
        """Rows with the same class get the same strengths from every LoRA here."""
        ck = (idx, device)
        c = self._cat.get(ck)
        if c is None:
            cuts = {0, self.seq_len}
            g = self.grouped.get((idx, "attn.qkv_proj"))
            if g is not None:
                for op in g[2]:
                    cuts.update((int(op[1]), int(op[2])))
            for _A, _B, _sc, spans in self.items.get((idx, "attn.qkv_proj"), ()):
                for a, b, _s in spans:
                    cuts.update((int(a), int(b)))
            bnd = torch.tensor(sorted(cuts), dtype=torch.int64, device=device)
            c = torch.searchsorted(bnd, torch.arange(self.seq_len, device=device), right=True)
            self._cat[ck] = c
        return c

    def _place_in_h(self, idx, tgt, x, n):
        ref = self._h.get(idx)
        h = ref() if ref is not None else None
        if h is None or x is None or x.dim() != 2 or x.shape[1] != h.shape[1]:
            return None
        hid = int(h.shape[1])
        if (x.dtype == h.dtype and h.stride() == (hid, 1)
                and (n == 1 or x.stride() == (hid, 1))):
            try:
                same = x.untyped_storage().data_ptr() == h.untyped_storage().data_ptr()
            except Exception:  # noqa: BLE001
                same = False
            if same:
                off = x.storage_offset() - h.storage_offset()
                if off >= 0 and off % hid == 0 and off // hid + n <= self.seq_len:
                    return ("slice", off // hid)
        where = f"blocks.{idx}.{tgt} got {n} rows of {self.seq_len}"
        if x.dtype != h.dtype:
            raise RuntimeError(f"{TAG}: {where} in {x.dtype}, the block input is {h.dtype}: "
                               f"another node casts rows before this layer, their places cannot be proven")
        ent = self._fp.get(idx)
        if ent is None:
            keys = self._keys(h)
            if keys is None:
                raise RuntimeError(f"{TAG}: {where}: rows in {h.dtype} cannot be matched")
            ks, order = torch.sort(keys)
            cls = self._row_class(idx, h.device)[order]
            clash = (ks[1:] == ks[:-1]) & (cls[1:] != cls[:-1])
            ent = (ks, order, ks[1:][clash])
            self._fp[idx] = ent
        ks, order, amb = ent
        kx = self._keys(x)
        pos = torch.searchsorted(ks, kx).clamp_(max=ks.numel() - 1)
        found = ks[pos] == kx
        sel = torch.where(found, order[pos], torch.full_like(pos, -1))
        if not bool(found.all()):
            # a LoRA adds nothing to an all-zero row (VSA pads): strength 0
            if not bool((x[~found] == 0).all()):
                raise RuntimeError(f"{TAG}: {where} that are not rows of this block's input: "
                                   f"another node changed them before this layer, their places cannot be proven")
        hit = found.nonzero().squeeze(1)
        if amb.numel() and bool(torch.isin(kx[hit], amb).any()):
            raise RuntimeError(f"{TAG}: {where}; some are identical to rows that need other "
                               f"strengths, so their places cannot be proven")
        xs = x if hit.numel() == n else x[hit]
        if not torch.equal(xs, h[sel[hit]]):
            raise RuntimeError(f"{TAG}: {where}: content match failed the exact check")
        return ("gather", sel)

    # rows of this call
    def _rows(self, idx, tgt, n, x=None, start_hint=None):
        key = (idx, tgt)
        c = self.cursor.get(key, 0)
        # The VSA tile order first: a permuted qkv call that happens to be
        # exactly seq_len rows long is still permuted, and the slice shortcut
        # gave its rows the strengths of the rows in their OLD places.
        if tgt == "attn.qkv_proj" and self.gather is not None:
            total = int(self.gather.numel())
            sel = self.gather[c:c + n]
            if sel.numel() != n:
                raise RuntimeError(f"{TAG}: blocks.{idx} qkv got {n} rows past the end of the "
                                   f"sparse tile order ({c}/{total})")
            self.cursor[key] = 0 if c + n >= total else c + n
            return ("gather", sel)
        if tgt == "attn.qkv_proj" and start_hint is None:
            placed = self._place_in_h(idx, tgt, x, n)
            if placed is not None:
                return placed
        if n == self.seq_len:
            # A whole-sequence call is always rows 0..n (also the dense call
            # after another node's chunked path gave up half-way).
            self.cursor[key] = 0
            return ("slice", 0)
        if start_hint is not None:
            # The caller said where this chunk starts (HTCSparseAttention's
            # producer): under inference_mode a slice has no _base to read.
            start = int(start_hint)
            if start < 0 or start + n > self.seq_len:
                raise RuntimeError(f"{TAG}: blocks.{idx}.{tgt} got {n} rows at row {start} of "
                                   f"{self.seq_len}: another node changed how H3 feeds this layer")
            return ("slice", start)
        start = _view_row(x, self.seq_len)
        if start is not None:
            # A row slice of the full block input: its place is exact, in
            # whatever order the caller feeds the chunks (core MLP halves,
            # H3-SLA's streaming producer).
            return ("slice", start)
        # Only qkv is fed by other nodes (H3-SLA's streaming producer, which
        # may reorder rows). Every other target is called by core alone, in
        # row order (whole or split, view or copy): the running cursor is exact.
        if x is not None and tgt == "attn.qkv_proj":
            # A copied part of the sequence (gathered rows): nothing says
            # which rows these are, and a guess would put the wrong
            # strengths on them.
            raise RuntimeError(
                f"{TAG}: blocks.{idx}.{tgt} got {n} copied rows of {self.seq_len}, so their "
                f"places cannot be proven (no view of this block's attention input, "
                f"no row hint, no norm1 to match against): please report the attention node in use "
                f"[input stride {tuple(x.stride())}, base "
                f"{None if x._base is None else (tuple(x._base.shape), tuple(x._base.stride()))}]")
        if c + n > self.seq_len:
            raise RuntimeError(f"{TAG}: blocks.{idx}.{tgt} got {n} rows at row {c} of "
                               f"{self.seq_len}: another node changed how H3 feeds this layer")
        self.cursor[key] = 0 if c + n >= self.seq_len else c + n
        return ("slice", c)

    def _weights(self, spans, device):
        key = (id(spans), device)
        w = self._w.get(key)
        if w is None:
            w = torch.zeros(self.seq_len + 1, dtype=torch.float32, device=device)  # last = pad
            for a, b, s in spans:
                w[a:b] = s
            self._w[key] = w
        return w

    def _gather_weights(self, gkey, total_r, ops, device, dtype):
        w = self._gw.get(gkey)
        if w is None:
            w = torch.zeros((self.seq_len + 1, total_r), dtype=dtype, device=device)
            for op in ops:
                if op[0] == "slice":
                    _, a, b, r0, r1, sv = op
                    w[a:b, r0:r1] = sv.to(dtype=dtype) if isinstance(sv, torch.Tensor) else float(sv)
                else:
                    _, a, b, idx_t, sv = op
                    w[a:b, idx_t] = sv.to(dtype=dtype)
            self._gw[gkey] = w
        return w

    def _sr(self, out):
        return self.stochastic and out.dtype == torch.bfloat16

    def _addmm(self, dst, lhs, B, alpha=1.0):
        """dst += alpha * lhs @ B.t(), plain or stochastic."""
        if self._sr(dst):
            _round_add_(dst, lhs, B, alpha=alpha)
        else:
            dst.addmm_(lhs.to(dst.dtype), B.t(), alpha=alpha)

    def _add(self, out, x, A, B, sc, spans, rows):
        kind, at = rows
        if kind == "slice":
            n = x.shape[0]
            for a, b, s in spans:
                lo, hi = max(a, at), min(b, at + n)
                if lo < hi:
                    self._addmm(out[lo - at:hi - at], F.linear(x[lo - at:hi - at], A), B, s * sc)
            return
        sel = torch.where(at >= 0, at, torch.full_like(at, self.seq_len))
        w = self._weights(spans, x.device)[sel] * sc
        self._addmm(out, F.linear(x, A) * w.to(x.dtype).unsqueeze(1), B)

    def _add_grouped(self, out, x, g_entry, rows):
        A_all, B_all, span_ops, gkey = g_entry
        kind, at = rows
        sr = self._sr(out)
        if kind == "slice":
            n = x.shape[0]
            for op in span_ops:
                a, b = op[1], op[2]
                lo, hi = max(a, at), min(b, at + n)
                if lo >= hi:
                    continue
                xs = x[lo - at:hi - at]
                if op[0] == "slice":
                    _, _, _, r0, r1, sv = op
                    A_sub = A_all[r0:r1]
                    B_sub = B_all[:, r0:r1]
                else:
                    _, _, _, idx_t, sv = op
                    A_sub = A_all[idx_t]
                    B_sub = B_all[:, idx_t]
                if not isinstance(sv, torch.Tensor):
                    self._addmm(out[lo - at:hi - at], F.linear(xs, A_sub), B_sub, float(sv))
                elif sr:
                    dA = F.linear(xs, A_sub).float().mul_(sv.float())
                    _round_add_(out[lo - at:hi - at], dA, B_sub)
                else:
                    dA = F.linear(xs, A_sub).mul_(sv)
                    out[lo - at:hi - at].addmm_(dA, B_sub.t())
            return
        if self._pad_idx is None or self._pad_idx.device != x.device:
            self._pad_idx = torch.tensor(self.seq_len, device=x.device, dtype=at.dtype)
        sel = torch.where(at >= 0, at, self._pad_idx)
        w = self._gather_weights(gkey, int(A_all.shape[0]), span_ops, x.device,
                                 torch.float32 if sr else x.dtype)[sel]
        if sr:
            dA = F.linear(x, A_all).float().mul_(w)
            _round_add_(out, dA, B_all)
        else:
            dA = F.linear(x, A_all).mul_(w)
            out.addmm_(dA, B_all.t())

    def _hook(self, idx, tgt):
        g_own = self.grouped.get((idx, tgt))
        own = () if g_own is not None else self.items.get((idx, tgt), ())
        g_fc2 = self.grouped.get((idx, "mlp.fc2")) if tgt == "mlp.fc1" else None
        fc2 = () if (g_fc2 is not None or tgt != "mlp.fc1") else self.items.get((idx, "mlp.fc2"), ())

        def hook(mod, inputs, out):
            x = inputs[0]
            if x.ndim != 2:
                raise RuntimeError(f"{TAG}: blocks.{idx}.{tgt} input {tuple(x.shape)} is not packed rows")
            rows = self._rows(idx, tgt, x.shape[0], x, getattr(mod, "_htc_row_start", None))
            if g_own is not None:
                self._add_grouped(out, x, g_own, rows)
            else:
                for A, B, sc, spans in own:
                    self._add(out, x, A, B, sc, spans, rows)
            if g_fc2 is not None:
                if rows[0] != "slice":
                    raise RuntimeError(f"{TAG}: blocks.{idx}.mlp.fc1 rows are not in order")
                at, n = rows[1], x.shape[0]
                parts = self.fc2_parts.setdefault(idx, [])
                A_all, B_all, span_ops, _ = g_fc2
                sr = self._sr(out)
                for op in span_ops:
                    a, b = op[1], op[2]
                    lo, hi = max(a, at), min(b, at + n)
                    if lo >= hi:
                        continue
                    h = self.swiglu(out[lo - at:hi - at])
                    if op[0] == "slice":
                        _, _, _, r0, r1, sv = op
                        A_sub = A_all[r0:r1]
                        B_sub = B_all[:, r0:r1]
                    else:
                        _, _, _, idx_t, sv = op
                        A_sub = A_all[idx_t]
                        B_sub = B_all[:, idx_t]
                    if not isinstance(sv, torch.Tensor):
                        parts.append((lo, F.linear(h, A_sub), B_sub, float(sv)))
                    elif sr:
                        parts.append((lo, F.linear(h, A_sub).float().mul_(sv.float()), B_sub, 1.0))
                    else:
                        parts.append((lo, F.linear(h, A_sub).mul_(sv), B_sub, 1.0))
            elif fc2:
                if rows[0] != "slice":
                    raise RuntimeError(f"{TAG}: blocks.{idx}.mlp.fc1 rows are not in order")
                at, n = rows[1], x.shape[0]
                parts = self.fc2_parts.setdefault(idx, [])
                h_cache = {}
                for A, B, sc, spans in fc2:
                    for a, b, s in spans:
                        lo, hi = max(a, at), min(b, at + n)
                        if lo < hi:
                            hk = (lo, hi)
                            h = h_cache.get(hk)
                            if h is None:
                                h = self.swiglu(out[lo - at:hi - at])
                                h_cache[hk] = h
                            parts.append((lo, F.linear(h, A).mul_(s * sc), B, 1.0))
            return out
        return _nocompile(hook)

    def _mlp_hook(self, idx):
        def hook(mod, inputs, out):
            # Core may call the whole MLP once per row chunk (MLP_CHUNK_TOKENS,
            # ComfyUI #18298): parts hold absolute rows, `out` starts at `base`.
            n = out.shape[0]
            base = 0 if n == self.seq_len else self.mlp_cursor.get(idx, 0)
            self.mlp_cursor[idx] = 0 if base + n >= self.seq_len else base + n
            for lo, dA, B, alpha in self.fc2_parts.pop(idx, ()):
                self._addmm(out[lo - base:lo - base + dA.shape[0]], dA, B, alpha=alpha)
            return out
        return _nocompile(hook)

    def __enter__(self):
        try:
            active_keys = set(self.grouped) | set(self.items)
            for i in sorted({i for i, _ in active_keys}):
                blk = self.blocks[i]
                if (i, "attn.qkv_proj") in active_keys and isinstance(getattr(blk, "norm1", None), torch.nn.Module):
                    self.handles.append(blk.norm1.register_forward_hook(self._norm1_hook(i)))
                for tgt in ("attn.qkv_proj", "attn.out_proj"):
                    if (i, tgt) in active_keys:
                        mod = blk.get_submodule(tgt)
                        self.handles.append(mod.register_forward_hook(self._hook(i, tgt)))
                if (i, "mlp.fc1") in active_keys or (i, "mlp.fc2") in active_keys:
                    self.handles.append(blk.mlp.fc1.register_forward_hook(self._hook(i, "mlp.fc1")))
                if (i, "mlp.fc2") in active_keys:
                    self.handles.append(blk.mlp.register_forward_hook(self._mlp_hook(i)))
        except Exception:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        for h in self.handles:
            h.remove()
        self.handles = []
        self.fc2_parts.clear()
        self.mlp_cursor.clear()
        self.cursor.clear()
        self._w.clear()
        self._gw.clear()
        self._pad_idx = None
        self._h.clear()
        self._fp.clear()
        self._cat.clear()
        return False


def _nocompile(fn):
    dis = getattr(getattr(torch, "compiler", None), "disable", None)
    return dis(fn) if dis is not None else fn


# --- runtime: the wrappers on the model ---------------------------------------

_RUNTIMES = weakref.WeakValueDictionary()


def _sparse_patch(transformer_options):
    """ComfyUI's sparse-attention patch object behind the attention override, if any."""
    seen, todo = set(), [transformer_options.get("optimized_attention_override")]
    while todo:
        f = todo.pop()
        if f is None or id(f) in seen:
            continue
        seen.add(id(f))
        if hasattr(f, "vsa_plan") and hasattr(f, "vsa"):
            return f
        for cell in (getattr(f, "__closure__", None) or ()):
            try:
                todo.append(cell.cell_contents)
            except ValueError:
                pass
    return None


def layout_for(dm, x, context, payload):
    """The PackedLayout the model will build for this call."""
    import comfy.ldm.minimax.model as mm
    payload = payload or {}
    v = x[0]
    pt, ph, pw = dm.patch_size
    t = v.shape[2] + (-v.shape[2]) % pt
    h = v.shape[3] + (-v.shape[3]) % ph
    w = v.shape[4] + (-v.shape[4]) % pw
    audio_t = x[1].shape[-1]
    lay = payload.get("layout")
    if lay is None or lay.signature != (context.shape[1], t, h, w, audio_t):
        lay = mm.PackedLayout(context.shape[1], t, h, w, audio_t,
                              keyframes=payload.get("keyframes"), refs=payload.get("refs"))
    return lay


class Runtime:
    """The key is derived from the content (LoRA files, strengths, blocks, add
    mode), never random, and the only public attribute: HTC's hop cache
    fingerprints the scalar settings in transformer_options and on wrapper
    owners, so a random or run-mutated public value would re-render every hop
    on every queue."""

    def __init__(self, specs, stochastic=False):
        self.specs = list(specs)
        self._stochastic = bool(stochastic)
        text = "||".join(sp.describe() for sp in self.specs) + f"||{'sr' if self._stochastic else 'bf16'}"
        self.key = f"{_OPT_KEY}_{hashlib.sha256(text.encode()).hexdigest()[:16]}"
        self._dev = {}
        self._step_plans = {}
        self._logged = False
        _RUNTIMES[self.key] = self

    def _on(self, device, dtype):
        """Pack each `(block, target)` onto `device` once per run so multiple LoRAs
        share one concatenated `(A_all, B_all)` without duplicate GPU weights."""
        k = (str(device), dtype)
        if k not in self._dev:
            moved = {}

            def mv(t):
                key = id(t)
                if key not in moved:
                    moved[key] = t.to(device, dtype, non_blocking=True)
                return moved[key]

            by_key = {}
            for sp_idx, sp in enumerate(self.specs):
                for bk, (A, B, sc) in sp.blocks.items():
                    by_key.setdefault(bk, []).append((sp_idx, mv(A), mv(B), float(sc)))
            packed = {}
            for bk, entries in by_key.items():
                if len(entries) == 1:
                    sp_idx, A_d, B_d, sc = entries[0]
                    r = int(A_d.shape[0])
                    rank_sig = ((sp_idx,), ((sp_idx, r, sc),))
                    packed[bk] = (A_d, B_d, ((sp_idx, 0, r, sc),), rank_sig)
                else:
                    A_all = torch.cat([e[1] for e in entries], dim=0)
                    B_all = torch.cat([e[2] for e in entries], dim=1)
                    meta = []
                    cur = 0
                    for sp_idx, A_d, _B_d, sc in entries:
                        r = int(A_d.shape[0])
                        meta.append((sp_idx, cur, cur + r, sc))
                        cur += r
                    meta_t = tuple(meta)
                    rank_sig = (
                        tuple(e[0] for e in entries),
                        tuple((sp_idx, r1 - r0, sc) for sp_idx, r0, r1, sc in meta_t),
                    )
                    packed[bk] = (A_all, B_all, meta_t, rank_sig)
            self._dev[k] = packed
        return self._dev[k]

    def _plan_for(self, lay, spans, packed, dev, dt, segs=None):
        """Compile per-rank-signature span execution ops once per layout signature.
        `segs`: the layout's segments with text split by token tag
        (`split_text_by_tags`); the layout's own when None."""
        segs = list(segs) if segs is not None else list(lay.segments)
        pk = (tuple(segs), tuple(tuple(sp) for sp in spans), str(dev), dt)
        cached = self._step_plans.get(pk)
        if cached is not None:
            return cached
        seg_groups = []
        for a, b, kind in segs:
            grp = KIND_GROUP.get(kind, "")
            act = tuple(
                (sp_idx, float(sp.strengths.get(grp, 0.0)))
                for sp_idx, sp in enumerate(self.specs)
                if spans[sp_idx] and float(sp.strengths.get(grp, 0.0)) != 0.0
            )
            if not act:
                continue
            if seg_groups and seg_groups[-1][1] == a and seg_groups[-1][2] == act:
                seg_groups[-1] = (seg_groups[-1][0], b, act)
            else:
                seg_groups.append((a, b, act))
        seg_maps = [(a, b, dict(act)) for a, b, act in seg_groups]

        ops_by_rsig = {}
        sv_dtype = torch.float32 if self._stochastic else dt
        grouped = {}
        for bk, (A_all, B_all, meta, rsig) in packed.items():
            ops = ops_by_rsig.get(rsig)
            if ops is None:
                built = []
                for a, b, amap in seg_maps:
                    act_slots = [(r0, r1, sc * amap[sp_idx])
                                 for sp_idx, r0, r1, sc in meta if sp_idx in amap]
                    if not act_slots:
                        continue
                    if len(act_slots) == 1:
                        r0, r1, coef = act_slots[0]
                        built.append(("slice", a, b, r0, r1, float(coef)))
                        continue
                    r_lo, r_hi = act_slots[0][0], act_slots[-1][1]
                    r_span = r_hi - r_lo
                    r_act = sum(r1 - r0 for r0, r1, _ in act_slots)
                    if (r_span - r_act) <= 32:
                        sv = torch.zeros((1, r_span), device=dev, dtype=sv_dtype)
                        for r0, r1, coef in act_slots:
                            sv[:, r0 - r_lo:r1 - r_lo] = coef
                        built.append(("slice", a, b, r_lo, r_hi, sv))
                    else:
                        idx_list = []
                        sv_list = []
                        for r0, r1, coef in act_slots:
                            idx_list.extend(range(r0, r1))
                            sv_list.extend([coef] * (r1 - r0))
                        idx_t = torch.tensor(idx_list, device=dev, dtype=torch.long)
                        sv = torch.tensor(sv_list, device=dev, dtype=sv_dtype).unsqueeze(0)
                        built.append(("gather_rank", a, b, idx_t, sv))
                ops = tuple(built)
                ops_by_rsig[rsig] = ops
            if ops:
                grouped[bk] = (A_all, B_all, ops, (rsig, len(ops)))
        self._step_plans[pk] = grouped
        return grouped

    def outer_sample_wrapper(self, executor, *args, **kwargs):
        guider = getattr(executor, "class_obj", None)
        mp = getattr(guider, "model_patcher", None)
        dev = getattr(mp, "load_device", None)
        dt_fn = getattr(mp, "model_dtype", None)
        dt = dt_fn() if callable(dt_fn) else None
        if dev is not None and getattr(dev, "type", "cpu") != "cpu" and dt is not None:
            self._on(dev, dt)
        self._logged = False
        try:
            return executor(*args, **kwargs)
        finally:
            self._dev.clear()
            self._step_plans.clear()

    def diffusion_wrapper(self, executor, x, timestep, context, transformer_options, *args, **kwargs):
        if (transformer_options or {}).get("_htc_swap_bypass_token_lora"):
            return executor(x, timestep, context, transformer_options, *args, **kwargs)
        dm = executor.class_obj
        lay = layout_for(dm, x, context, kwargs.get("minimax_payload"))
        segs = split_text_by_tags(
            lay.segments, (kwargs.get("minimax_payload") or {}).get("text_token_tags"))
        spans = [spans_for(segs, sp.strengths) for sp in self.specs]
        if not any(spans):
            return executor(x, timestep, context, transformer_options, *args, **kwargs)
        dev, dt = x[0].device, x[0].dtype
        packed = self._on(dev, dt)
        grouped = self._plan_for(lay, spans, packed, dev, dt, segs=segs)
        if not grouped:
            return executor(x, timestep, context, transformer_options, *args, **kwargs)
        patch = _sparse_patch(transformer_options or {})
        gather = None
        if patch is not None and getattr(patch, "vsa", False):
            gather = patch.vsa_plan(lay, dev)["src"]
        if not self._logged:
            self._logged = True
            seg = " ".join(f"{k}:{b - a}" for a, b, k in lay.segments)
            print(f"[{TAG}] " + " || ".join(
                f"{sp.name} blocks {sp.block_range[0]}-{sp.block_range[1]} "
                + " ".join(f"{k} {v:g}" for k, v in sp.strengths.items()) for sp in self.specs)
                + f" | rows {lay.seq_len} [{seg}]"
                + (" | add fp32-stochastic" if self._stochastic else "")
                + (" | sparse vsa order" if gather is not None else ""),
                flush=True)
        with Session(dm.blocks, None, lay.seq_len, gather=gather, stochastic=self._stochastic, grouped=grouped):
            return executor(x, timestep, context, transformer_options, *args, **kwargs)


def install(model, specs, stochastic=False):
    """Clone `model` with `specs` (one Spec or a list) added to its token-LoRA
    runtime (one per model). A later node's add mode wins for the whole stack."""
    import comfy.patcher_extension as pe
    if isinstance(specs, Spec):
        specs = [specs]
    m = model.clone()
    to = m.model_options.setdefault("transformer_options", {})
    old_key = to.get(_OPT_KEY)
    old = _RUNTIMES.get(old_key) if old_key else None
    all_specs = (old.specs if old is not None else []) + list(specs)
    if old_key:
        m.remove_wrappers_with_key(pe.WrappersMP.OUTER_SAMPLE, old_key)
        m.remove_wrappers_with_key(pe.WrappersMP.DIFFUSION_MODEL, old_key)
    rt = Runtime(all_specs, stochastic=stochastic)
    m.add_wrapper_with_key(pe.WrappersMP.OUTER_SAMPLE, rt.key, rt.outer_sample_wrapper)
    m.add_wrapper_with_key(pe.WrappersMP.DIFFUSION_MODEL, rt.key, rt.diffusion_wrapper)
    to[_OPT_KEY] = rt.key
    return m, rt


def strip(model):
    """Remove this loader's wrappers from `model` (a clone the caller owns), for
    passes meant to run on the plain model (the upsample re-draws). -> count."""
    to = getattr(model, "model_options", {}).get("transformer_options", {})
    key = to.pop(_OPT_KEY, None)
    if not key or not hasattr(model, "remove_wrappers_with_key"):
        return 0
    import comfy.patcher_extension as pe
    model.remove_wrappers_with_key(pe.WrappersMP.OUTER_SAMPLE, key)
    model.remove_wrappers_with_key(pe.WrappersMP.DIFFUSION_MODEL, key)
    rt = _RUNTIMES.get(key)
    return len(rt.specs) if rt is not None else 1


# --- the node -------------------------------------------------------------------

def _check_model(model, blocks, name):
    try:
        dm = model.get_model_object("diffusion_model")
        mblocks = dm.blocks
    except Exception:
        return
    bad = []
    for (i, tgt), (A, B, _) in blocks.items():
        if i >= len(mblocks):
            bad.append(f"blocks.{i} (model has {len(mblocks)})")
            continue
        mod = mblocks[i].get_submodule(tgt)
        in_f = getattr(mod, "in_features", None)
        out_f = getattr(mod, "out_features", None)
        if in_f is None or out_f is None:
            w = mod.weight
            out_f, in_f = int(w.shape[0]), int(w.shape[1])
        if A.shape[1] != in_f or B.shape[0] != out_f:
            bad.append(f"blocks.{i}.{tgt} {B.shape[0]}x{A.shape[1]} vs {out_f}x{in_f}")
    if bad:
        raise RuntimeError(f"{TAG}: {name} does not fit this model ({len(bad)} layers), e.g. {bad[:3]}")
    for (i, tgt), (A, B, _) in blocks.items():
        for p in model.patches.get(f"diffusion_model.blocks.{i}.{tgt}.weight", []):
            ws = getattr(p[1], "weights", None)
            if (ws and torch.is_tensor(ws[0]) and tuple(ws[0].shape) == tuple(B.shape)
                    and torch.equal(ws[0].detach().to("cpu", B.dtype), B)):
                raise RuntimeError(f"{TAG}: {name} is also in a normal LoRA loader on this model; "
                                   "remove it there, or it is applied twice.")


def plan_slots(slots, loaded, other_mode=OTHER_KEYS[0], extra_all=None, disabled=()):
    """Decide what each slot does. `slots`: [(letter, file, strengths, (lo, hi), refiner)];
    `loaded`: file -> (blocks, refiner_sd, other_sd). -> (specs_in [(name, file, blocks,
    strengths, range)], patches [(sd, strength, note)], lines)."""
    extra_all = extra_all or {}
    letters = _OTHER_LETTERS[OTHER_KEYS.index(other_mode)] if other_mode in OTHER_KEYS else ""
    live = [s for s in slots if s[0] not in disabled and s[1] not in (None, "", NONE)]
    lines = [f"{s[0]} '{s[1]}': off" for s in slots if s[0] in disabled and s[1] not in (None, "", NONE)]
    patches = []
    for L, nm, _st, _rg, rf in live:
        blocks, refiner, other = loaded[nm]
        if rf != 0.0 and refiner:
            patches.append((refiner, rf, f"{L} refiner {len(refiner)} weights @ {rf:g}"))
    first = {}
    for L, nm, *_ in live:
        first.setdefault(nm, L)
    for L, nm, *_ in live:
        other = loaded[nm][2]
        if not other:
            continue
        applies = extra_all[L] if L in extra_all else (L in letters)
        if applies:
            patches.append((other, 1.0, f"{L} {len(other)} non-block weights on all tokens @ 1"))
        elif first[nm] == L:
            lines.append(f"{L} '{nm}': {len(other)} weights that cannot be split by token skipped "
                         "(timestep/AdaLN, norms, final layer); other_keys applies them to all tokens")
    # same file + same block range -> one term with summed strengths
    groups = []
    for s in live:
        for g in groups:
            if g[0][1] == s[1] and g[0][3] == s[3]:
                g.append(s)
                break
        else:
            groups.append([s])
    specs = []
    for g in groups:
        L = "+".join(s[0] for s in g)
        nm, (lo, hi) = g[0][1], g[0][3]
        blocks = {k: v for k, v in loaded[nm][0].items() if lo <= k[0] <= hi}
        st = {k: float(sum(s[2][k] for s in g)) for k in g[0][2]}
        head = f"{L} '{nm}' blocks {lo}-{hi} " + " ".join(f"{k} {v:g}" for k, v in st.items())
        if not blocks or all(v == 0.0 for v in st.values()):
            lines.append(head + ": nothing to apply in these blocks")
            continue
        specs.append((f"{L} {nm}", nm, blocks, st, (lo, hi)))
        lines.append(head + f" ({len(blocks)} layers)" + (" shared file" if first[nm] != g[0][0] else ""))
    return specs, patches, lines


def _v3_inputs_from_v1(io, v1):
    """V1 INPUT_TYPES dict -> (V3 inputs, hidden), same order. Unknown option = TypeError."""
    import re as _re
    rename = {"forceInput": "force_input", "dynamicPrompts": "dynamic_prompts",
              "defaultInput": "default_input", "rawLink": "raw_link"}
    by_type = {}
    for attr in dir(io):
        t = getattr(getattr(io, attr), "io_type", None)
        if isinstance(t, str) and hasattr(getattr(io, attr), "Input"):
            by_type.setdefault(t, getattr(io, attr))
    inputs = []
    for group in ("required", "optional"):
        for name, spec in (v1.get(group) or {}).items():
            kind = spec[0]
            opts = dict(spec[1]) if len(spec) > 1 else {}
            kw = {rename.get(k) or _re.sub(r"(?<!^)(?=[A-Z])", "_", k).lower(): v for k, v in opts.items()}
            if group == "optional":
                kw["optional"] = True
            if isinstance(kind, (list, tuple)):
                inputs.append(io.Combo.Input(name, options=list(kind), **kw))
            elif kind == "COMBO":
                multi = kw.pop("multiselect", False)
                ctor = io.MultiCombo.Input if multi else io.Combo.Input
                inputs.append(ctor(name, **kw))
            elif kind in by_type:
                inputs.append(by_type[kind].Input(name, **kw))
            else:
                inputs.append(io.Custom(kind).Input(name, **kw))
    hidden = [io.Hidden(v) for v in (v1.get("hidden") or {}).values()]
    return inputs, hidden


class _HTCTokenLoRAImpl:
    @classmethod
    def _v1_input_types(cls):
        import folder_paths
        loras = folder_paths.get_filename_list("loras")
        step = {"step": 0.01}

        def fl(d, tip, lo=-4.0):
            return ("FLOAT", {"default": d, "min": lo, "max": 4.0, **step, "tooltip": tip})

        def blk(d, tip):
            return ("INT", {"default": d, "min": 0, "max": N_BLOCKS - 1, "tooltip": tip})

        def slot(L, file_tip, video, audio, ref, text, refiner, ref_tip_extra=""):
            p = L.lower()
            return {
                f"lora_{p}": ([NONE] + loras if L != "A" else loras, {"tooltip": file_tip}),
                f"{p}_video": fl(video, f"LoRA {L} on the video being made. 1 = as a normal loader, 0 = off."),
                f"{p}_audio": fl(audio, f"LoRA {L} on the soundtrack. 0 = the sound is made by the plain model: "
                                        "use it for a look or style LoRA that changes voices or adds noise."),
                f"{p}_reference": fl(ref, f"LoRA {L} on the reference pictures, reference clips and pinned frames "
                                          f"(the join between hops). -1 = same as {p}_video. 0 keeps the "
                                          "references read by the plain model, which can hold identity closer.", -1.0),
                f"{p}_text": fl(text, f"LoRA {L} on the prompt's rows inside the 50 blocks" + ref_tip_extra + "."),
                f"{p}_refiner": fl(refiner, f"LoRA {L}'s text refiner part (if it has one), applied as a normal "
                                            "weight patch at this strength. 0 = left out."),
                f"{p}_block_start": blk(0, f"First of H3's 50 blocks LoRA {L} is used in (0-{N_BLOCKS - 1})."),
                f"{p}_block_end": blk(N_BLOCKS - 1, f"Last block LoRA {L} is used in."),
            }
        req = {"model": ("MODEL", {"tooltip": "An H3 model. Chain several of these nodes to stack more."})}
        req.update(slot("A", "LoRA A, usually the video LoRA.", 1.0, 0.0, -1.0, 1.0, 1.0))
        req.update(slot("B", "LoRA B, usually the audio LoRA. None = A only.", 0.0, 1.0, 0.0, 0.0, 0.0,
                        " (adds to A's text on the same rows)"))
        req["other_keys"] = (list(OTHER_KEYS), {"default": OTHER_KEYS[0], "tooltip": (
            "Parts of a LoRA that cannot be split by token (timestep / AdaLN, norms, final layer, "
            "patch embeddings). skip leaves them out (the console says how many); the other modes "
            "apply that slot's parts everywhere as a normal patch at 1.0.")})
        req["add_mode"] = (list(ADD_MODES), {"default": ADD_MODES[0], "tooltip": (
            "bf16: plain add, as a runtime LoRA. fp32_stochastic: adds in fp32 and rounds with an "
            "unbiased tie-break, closer to an fp32 weight merge for tiny terms; a bit slower.")})
        opt = slot("C", "LoRA C, e.g. a look or style LoRA kept off the soundtrack. None = off.",
                   1.0, 0.0, -1.0, 0.0, 0.0, " (adds to A/B's text on the same rows)")
        opt["extra_loras"] = ("STRING", {"default": "[]", "tooltip": (
            "Slots D, E, ... added with the Add LoRA button, as JSON. Edited by the node's panel.")})
        opt["disabled_loras"] = ("STRING", {"default": "[]", "tooltip": (
            "Slot letters switched off with the checkbox, as JSON. Their settings stay.")})
        opt["adaln_fix"] = (list(ADALN_MODES), {"default": ADALN_MODES[0], "tooltip": (
            "Built-in AdaLN LoRA adapter for dense vs curve-form pruned H3 models: "
            "port (recommended) converts mismatched AdaLN deltas onto this checkpoint's basis automatically; "
            "strip removes incompatible AdaLN patches while keeping the rest of the LoRA; off skips.")})
        return {"required": req, "optional": opt}


    def apply(self, model, lora_a, a_video, a_audio, a_reference, a_text, a_refiner, a_block_start, a_block_end,
              lora_b, b_video, b_audio, b_reference, b_text, b_refiner, b_block_start, b_block_end,
              other_keys=OTHER_KEYS[0], add_mode=ADD_MODES[0],
              lora_c=NONE, c_video=1.0, c_audio=0.0, c_reference=-1.0, c_text=0.0, c_refiner=0.0,
              c_block_start=0, c_block_end=N_BLOCKS - 1, extra_loras="[]", disabled_loras="[]",
              adaln_fix=ADALN_MODES[0]):
        import os
        import comfy.sd
        import comfy.utils
        import folder_paths

        def rng(a, b):
            return (min(int(a), int(b)), max(int(a), int(b)))
        slots = [("A", lora_a, strengths_of(a_video, a_audio, a_reference, a_text), rng(a_block_start, a_block_end), float(a_refiner)),
                 ("B", lora_b, strengths_of(b_video, b_audio, b_reference, b_text), rng(b_block_start, b_block_end), float(b_refiner)),
                 ("C", lora_c, strengths_of(c_video, c_audio, c_reference, c_text), rng(c_block_start, c_block_end), float(c_refiner))]
        extra_all = {}
        for L, rec in parse_extra(extra_loras, folder_paths.get_filename_list("loras")):
            slots.append((L, rec["lora_name"], strengths_of(rec["video"], rec["audio"], rec["reference"], rec["text"]),
                          rng(rec["block_start"], rec["block_end"]), float(rec["refiner"])))
            extra_all[L] = rec["all_tokens"]
        disabled = parse_disabled(disabled_loras, {s[0] for s in slots})

        loaded, file_ids = {}, {}
        for L, nm, *_ in slots:
            if L in disabled or nm in (None, "", NONE) or nm in loaded:
                continue
            path = folder_paths.get_full_path_or_raise("loras", nm)
            st = os.stat(path)
            ck = (os.path.normcase(os.path.abspath(path)), int(st.st_size), int(st.st_mtime_ns))
            cached = _PARSE_CACHE.get(ck)
            if cached is None:
                blocks, refiner, other = parse(comfy.utils.load_torch_file(path, safe_load=True))
                if blocks:
                    if len(_PARSE_CACHE) >= _PARSE_CACHE_MAX:
                        _PARSE_CACHE.pop(next(iter(_PARSE_CACHE)), None)
                    _PARSE_CACHE[ck] = (blocks, refiner, other)
            else:
                blocks, refiner, other = cached
            if not blocks:
                raise RuntimeError(f"{TAG}: {nm} (slot {L}) has no H3 block layers "
                                   "(blocks.N.attn.qkv_proj / out_proj / mlp.fc1 / fc2). It may use "
                                   "Diffusers names: load it with a normal LoRA loader.")
            _check_model(model, blocks, nm)
            loaded[nm] = (blocks, dict(refiner), dict(other))
            file_ids[nm] = f"{st.st_size}:{int(st.st_mtime)}"

        specs_in, patches, lines = plan_slots(slots, loaded, other_keys, extra_all, disabled)
        m = model
        for sd, s, note in patches:
            m, _ = comfy.sd.load_lora_for_models(m, None, sd, float(s), 0.0)
            lines.append(note)
        if adaln_fix != "off":
            from . import htc_adaln as _adaln  # noqa: PLC0415
            m, _adaln_rep = _adaln.fix_model_safe(m, mode=adaln_fix)
            if _adaln_rep.get("keys"):
                lines.append(_adaln.format_report(_adaln_rep))
        if not specs_in:
            print(f"[{TAG}] nothing to apply in the blocks:\n  " + "\n  ".join(lines), flush=True)
            return (m if m is not model else model.clone(),)
        specs = [Spec(name, blocks, st, rg, file_id=file_ids[nm]) for name, nm, blocks, st, rg in specs_in]
        m, rt = install(m, specs, stochastic=(add_mode == "fp32_stochastic"))
        print(f"[{TAG}] {len(specs)} LoRA set(s)" + (f", add {add_mode}" if add_mode != ADD_MODES[0] else "")
              + (f", stacked with {len(rt.specs) - len(specs)} from an earlier node" if len(rt.specs) > len(specs) else "")
              + ":\n  " + "\n  ".join(lines), flush=True)
        return (m,)


class HTCTokenLoRA(io.ComfyNode, _HTCTokenLoRAImpl):
    """V3 schema for HTCTokenLoRA; the implementation lives in _HTCTokenLoRAImpl.

    Also inherits _HTCTokenLoRAImpl so existing callers of the V1 API (HTCTokenLoRA().apply(...),
    HTCTokenLoRA.<helper>) keep working; core sees only the V3 hooks below."""

    @classmethod
    def define_schema(cls):
        inputs, hidden = _v3_inputs_from_v1(io, _HTCTokenLoRAImpl._v1_input_types())
        return io.Schema(
            node_id='HTCTokenLoRA',
            display_name='H3 Token LoRA (HTC)',
            category="Hand Tie Clips",
            description="Loads H3 LoRAs per kind of token: each slot gives the video, the soundtrack, the "
                "reference pictures and the prompt their own strength (video 1, audio 0 keeps the "
                "voices on the plain model). Slots A, B, C plus Add LoRA; chain nodes to stack more.",
            inputs=inputs,
            outputs=[
                io.Model.Output(),
            ],
            hidden=hidden,
        )

    @classmethod
    def execute(cls, **kwargs):
        result = _HTCTokenLoRAImpl().apply(**kwargs)
        if isinstance(result, dict):
            return io.NodeOutput.from_dict(result)
        return io.NodeOutput(*result) if result is not None else io.NodeOutput()


NODE_CLASS_MAPPINGS = {"HTCTokenLoRA": HTCTokenLoRA}
NODE_DISPLAY_NAME_MAPPINGS = {"HTCTokenLoRA": "H3 Token LoRA (HTC)"}
