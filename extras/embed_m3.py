#!/usr/bin/env python3
"""hua-seed · Optional local semantic embeddings (BGE-M3 int8 ONNX, offline).

Protocol: one text per line on stdin -> one JSON float vector per line on stdout.
"""
import os
import sys
from pathlib import Path

try:
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer
    _DEPS_OK = True
    _DEPS_ERR = ""
except Exception as e:
    np = ort = Tokenizer = None  # type: ignore
    _DEPS_OK = False
    _DEPS_ERR = str(e)

ROOT = Path(__file__).resolve().parent.parent
M = ROOT / "models" / "bge-m3-fp32"
if os.environ.get("EMBED_INT8") or not (M / "bge-m3-v2.onnx").exists():
    M = ROOT / "models" / "bge-m3"

_sess = None
_tok = None


def load():
    global _sess, _tok
    if not _DEPS_OK:
        raise RuntimeError(
            "Optional embedding dependencies missing: pip install numpy onnxruntime tokenizers (%s)" % _DEPS_ERR
        )
    if _sess is None:
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 4
        opts.log_severity_level = 3
        model_file = M / "bge-m3-v2.onnx" if (M / "bge-m3-v2.onnx").exists() else M / "onnx" / "model_int8.onnx"
        _sess = ort.InferenceSession(str(model_file), opts, providers=["CPUExecutionProvider"])
        _tok = Tokenizer.from_file(str(M / "tokenizer.json"))
        _tok.enable_truncation(max_length=512)
        _tok.enable_padding(length=None)
    return _sess, _tok


def encode(texts):
    sess, tok = load()
    names = [i.name for i in sess.get_inputs()]
    outs = []
    for t in texts:
        enc = tok.encode(t)
        feed = {}
        ids = np.array([enc.ids], dtype=np.int64)
        mask = np.array([enc.attention_mask], dtype=np.int64)
        for n in names:
            if "input_ids" in n:
                feed[n] = ids
            elif "attention_mask" in n:
                feed[n] = mask
            elif "token_type" in n:
                feed[n] = np.zeros_like(ids)
        raw = sess.run(None, feed)[0]
        if raw.ndim == 3:
            vec = raw[0][:len(enc.ids)].mean(axis=0)
        else:
            vec = raw[0]
        v = vec / (np.linalg.norm(vec) + 1e-9)
        outs.append([round(float(x), 5) for x in v])
    return outs


def main():
    texts = [ln.rstrip("\n") for ln in sys.stdin]
    texts = [t for t in texts if t.strip()]
    for v in encode(texts):
        print("[" + ",".join(str(x) for x in v) + "]")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
