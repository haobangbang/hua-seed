#!/usr/bin/env python3
"""Optional resident embedding server: one line of text in -> one JSON vector out.

Modes:
  python3 embed_serve.py            # stdin/stdout pipe mode
  python3 embed_serve.py --serve    # 127.0.0.1:8793 singleton daemon (auto-exits after idle timeout)
"""
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from extras import embed_m3  # noqa: E402

PORT = 8793
HOST = "127.0.0.1"
IDLE_SECONDS = int(os.environ.get("EMBED_IDLE_SECONDS") or 300)
READY = ROOT / "data" / "embed.ready"


def _load():
    os.environ.setdefault("EMBED_INT8", "1")
    embed_m3.load()


def _serve() -> int:
    _load()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind((HOST, PORT))
    except OSError:
        print("ALREADY_RUNNING", flush=True)
        return 0
    s.listen(8)
    s.settimeout(1.0)
    READY.parent.mkdir(parents=True, exist_ok=True)
    READY.write_text(str(os.getpid()), "utf-8")
    lock = threading.Lock()
    last = time.time()

    def client(conn):
        nonlocal last
        with conn:
            f = conn.makefile("rwb")
            for raw in f:
                text = raw.decode("utf-8", "replace").strip()
                if not text:
                    continue
                last = time.time()
                try:
                    with lock:
                        vec = embed_m3.encode([text])[0]
                    out = json.dumps(vec)
                except Exception as e:  # noqa: BLE001
                    out = json.dumps({"error": str(e)[:80]})
                f.write((out + "\n").encode())
                f.flush()

    try:
        while True:
            try:
                conn, _ = s.accept()
            except socket.timeout:
                if time.time() - last > IDLE_SECONDS:
                    break
                continue
            threading.Thread(target=client, args=(conn,), daemon=True).start()
    finally:
        try:
            READY.unlink()
        except OSError:
            pass
        s.close()
    return 0


def _pipe() -> int:
    _load()
    print("READY", flush=True)
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            print(json.dumps(embed_m3.encode([text])[0]), flush=True)
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"error": str(e)[:80]}), flush=True)
    return 0


if __name__ == "__main__":
    if "--serve" in sys.argv:
        raise SystemExit(_serve())
    raise SystemExit(_pipe())
