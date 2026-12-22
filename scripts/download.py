"""Fetch pinned, checksum-verified weights. No remote model code."""

import hashlib
import time
import urllib.request
from pathlib import Path

base = "https://huggingface.co/Xenova/all-MiniLM-L6-v2/resolve/751bff37182d3f1213fa05d7196b954e230abad9/"


def fetch():
    Path("models").mkdir(exist_ok=True)
    for name, expected in {
        "tokenizer.json": "da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0",
        "onnx/model_quantized.onnx": "afdb6f1a0e45b715d0bb9b11772f032c399babd23bfc31fed1c170afc848bdb1",
    }.items():
        dest = Path("models") / Path(name).name
        for attempt in range(3):
            try:
                if (
                    dest.exists()
                    and hashlib.sha256(dest.read_bytes()).hexdigest() == expected
                ):
                    break
                with urllib.request.urlopen(base + name, timeout=90) as response:
                    data = response.read()
                if hashlib.sha256(data).hexdigest() != expected:
                    raise ValueError("Embedding asset checksum mismatch")
                dest.write_bytes(data)
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2**attempt)
        print("Verified", dest)


if __name__ == "__main__":
    fetch()
