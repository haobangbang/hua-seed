#!/usr/bin/env python3
"""常驻的向量服务：一行文字进，一行 JSON 向量出。

两种模式：
  python3 embed_serve.py            # stdin 管道（旧协议，批量/兜底）
  python3 embed_serve.py --serve    # 127.0.0.1:8793 单例服务（2026-11-26 Phase 5）

单例：端口 bind 失败就说明已经有一个在跑，直接退出。空闲 5 分钟没请求自动退出，
省 542MB 内存；下次 memory_search 会自己把它拉起来（模型加载约 1 秒）。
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
