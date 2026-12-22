"""Cosine search with a deliberately narrow equivalence check."""

import asyncio
import hashlib
import json
import re
import time
from collections import OrderedDict

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer


class Semantic:
    def __init__(self):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self.model = ort.InferenceSession(
            "models/model_quantized.onnx", opts, providers=["CPUExecutionProvider"]
        )
        self.tok = Tokenizer.from_file("models/tokenizer.json")
        self.items = OrderedDict()

    def embed(self, text):
        ids = self.tok.encode(text).ids
        if len(ids) > 128:
            return None
        tokens = np.array([ids], dtype=np.int64)
        data = {
            "input_ids": tokens,
            "attention_mask": np.ones_like(tokens),
            "token_type_ids": np.zeros_like(tokens),
        }
        v = self.model.run(
            None, {i.name: data[i.name] for i in self.model.get_inputs()}
        )[0][0].mean(axis=0)
        return v / max(np.linalg.norm(v), 1e-9)

    async def lookup(self, team, body, route, version):
        ms = body["messages"]
        if (
            not team["ttl"]
            or len(ms) != 1
            or ms[0]["role"] != "user"
            or set(ms[0]) != {"role", "content"}
            or body.get("temperature", 0) != 0
            or any(
                k in body
                for k in (
                    "tools",
                    "response_format",
                    "tool_choice",
                    "seed",
                    "stop",
                    "top_p",
                )
            )
        ):
            return None, None
        q = ms[0]["content"]
        if (
            not isinstance(q, str)
            or len(q) > 420
            or not re.fullmatch(r"[A-Za-z ,?'.-]+", q)
            or re.search(
                r"\b(my|me now|i|our|today|latest|now|your|current|tomorrow|time|random|yesterday|price|weather|live|mine)\b",
                q,
                re.I,
            )
        ):
            return None, None
        # Preserve word order, entities, punctuation inside the question and negation.
        signature = (
            re.sub(
                r"^(?:please |can you |could you |tell me )+", "", q.strip(), flags=re.I
            )
            .rstrip("?. ")
            .strip()
        )
        signature = signature[:1].lower() + signature[1:]
        signature = re.sub(r"^what's ", "what is ", signature)
        signature = re.sub(
            r"^(?:which city is|name|what is) the capital (?:city )?of ",
            "capital of ",
            signature,
        )
        signature = re.sub(
            r"^(?:define|what is|give a definition of) ", "define ", signature
        )
        options = {k: v for k, v in body.items() if k != "messages"}
        namespace = hashlib.sha256(
            json.dumps(
                [
                    team["id"],
                    team["policy"],
                    route,
                    version,
                    team["ttl"],
                    options,
                    signature,
                ],
                sort_keys=True,
            ).encode()
        ).digest()
        v = await asyncio.to_thread(self.embed, q)
        if v is None:
            return None, None
        now = time.monotonic()
        for key, (ns, vec, expiry, answer) in list(self.items.items())[::-1]:
            if expiry <= now:
                del self.items[key]
            elif ns == namespace and float(vec @ v) + 1e-6 >= team["threshold"]:
                self.items.move_to_end(key)
                return (namespace, v), answer
        return (namespace, v), None

    def put(self, candidate, ttl, reply, provider):
        if not candidate:
            return
        choice = reply["choices"][0]
        if (
            choice["finish_reason"] != "stop"
            or not choice["message"].get("content")
            or choice["message"].get("tool_calls")
        ):
            return
        ns, v = candidate
        key = (ns, v.tobytes())
        self.items[key] = (ns, v, time.monotonic() + ttl, (reply, provider))
        while len(self.items) > 1500:
            self.items.popitem(last=False)
