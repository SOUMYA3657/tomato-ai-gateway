import json
import re
import unicodedata
from copy import deepcopy

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError


class Reject(Exception):
    def __init__(self, code, status=400):
        self.code, self.status = code, status


patterns = [
    ("EMAIL", re.compile(r"(?<![\w.+-])[\w.+-]{1,128}@[\w.-]{1,253}\.[a-zA-Z]{2,}")),
    ("PAN", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{5}[0-9]{4}[A-Za-z](?![A-Za-z0-9])")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?91[ .-]?|0)?[6-9]\d{4}[ .-]?\d{5}(?!\d)")),
    ("AADHAAR", re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")),
    (
        "PHONE",
        re.compile(
            r"(?<!\d)(?:\+?\d{1,3}[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)"
        ),
    ),
    ("PHONE", re.compile(r"(?<!\d)(?:\+\d{1,3}[ -]?)?(?:\d[ -]?){9}\d(?!\d)")),
    (
        "NAME",
        re.compile(
            r"((?:मेरा नाम|नाम है|श्रीमान|श्रीमती)\s+)(?:[\u0900-\u0963]+)(?:\s+(?!है)[\u0900-\u0963]+)?"
        ),
    ),
]


_pii_marker = re.compile(r"[@\d\u0900-\u097f]")


def redact(s):
    # Every supported pattern contains a digit, @ or Devanagari text.
    if not _pii_marker.search(s):
        return s
    for kind, rx in patterns:
        s = rx.sub((r"\1" if kind == "NAME" else "") + "[" + kind + "]", s)
    return s


def clean(x):
    if type(x) is int and 10 <= len(str(x)) <= 12 and redact(str(x)) != str(x):
        return redact(str(x))
    if isinstance(x, str):
        return redact(x)
    if isinstance(x, list):
        return [clean(v) for v in x]
    if isinstance(x, dict):
        return {redact(k): clean(v) for k, v in x.items()}
    return x


def normalized(s):
    return "".join(
        c
        for c in unicodedata.normalize("NFKC", s).casefold()
        if c.isalnum() or unicodedata.category(c).startswith("M")
    )


def policy(body, team):
    # Tool arguments and results may contain JSON encoded inside a string.
    # Inspect decoded values too, including Unicode escapes and numeric IDs.
    blocked = json.loads(team["blocked"])
    raw = normalized(json.dumps(body, ensure_ascii=False)) if blocked else ""
    if any(m["role"] == "tool" for m in body["messages"]):
        body = deepcopy(body)
    decoded = []
    for message in body["messages"]:
        fields = [(call["function"], "arguments") for call in message.get("tool_calls") or []]
        if message["role"] == "tool":
            fields.append((message, "content"))
        for obj, key in fields:
            try:
                value = json.loads(obj[key])
            except ValueError:
                continue
            decoded.append(value)
            safe = clean(value)
            if safe != value:
                obj[key] = json.dumps(safe, ensure_ascii=False, allow_nan=False)
    if blocked and decoded:
        raw += normalized(json.dumps(decoded, ensure_ascii=False))
    if any(normalized(t) and normalized(t) in raw for t in blocked):
        raise Reject("blocked_topic", 403)
    return clean(body)


def validate_tools(messages):
    pending = set()
    for m in messages:
        calls = m.get("tool_calls")
        if m["role"] == "tool":
            ident = m.get("tool_call_id")
            if ident not in pending or calls:
                raise Reject("unmatched_tool_call")
            pending.remove(ident)
        elif pending:
            raise Reject("missing_tool_result")
        if calls:
            if m["role"] != "assistant" or not isinstance(calls, list):
                raise Reject("invalid_tool_call")
            for call in calls:
                ident = call.get("id")
                function = call.get("function")
                if (
                    not isinstance(ident, str)
                    or not ident
                    or ident in pending
                    or call.get("type") != "function"
                    or not isinstance(function, dict)
                    or not isinstance(function.get("name"), str)
                    or not isinstance(function.get("arguments"), str)
                ):
                    raise Reject("invalid_tool_call")
                pending.add(ident)
    if pending:
        raise Reject("missing_tool_result")


def inspect_schema(x, depth=0):
    if depth > 12:
        raise Reject("schema_too_deep")
    if isinstance(x, dict):
        if any(
            k in x
            for k in (
                "$ref",
                "$dynamicRef",
                "pattern",
                "patternProperties",
                "unevaluatedProperties",
            )
        ):
            raise Reject("unsupported_schema_keyword")
        for v in x.values():
            inspect_schema(v, depth + 1)
    if isinstance(x, list):
        for v in x:
            inspect_schema(v, depth + 1)


def schema_for(body):
    fmt = body.get("response_format") or {}
    if fmt.get("type") != "json_schema":
        return None
    schema = fmt["json_schema"]["schema"]
    if (
        not isinstance(schema, dict)
        or len(json.dumps(schema)) > 6000
        or body.get("tools")
    ):
        raise Reject("invalid_schema_or_tools")
    inspect_schema(schema)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise Reject("invalid_schema")
    body.pop("response_format")
    body["messages"].insert(
        0,
        {
            "role": "system",
            "content": "Return only valid JSON matching this schema: "
            + json.dumps(schema),
        },
    )
    return Draft202012Validator(schema)


def valid(validator, reply):
    try:
        value = json.loads(
            reply["choices"][0]["message"]["content"], parse_constant=lambda x: int(x)
        )
        return validator.is_valid(value)
    except (ValueError, TypeError, KeyError, RecursionError):
        return False


def render(template, variables):
    def sub(m):
        if m[1] not in variables:
            raise Reject("missing_prompt_variable")
        return str(variables[m[1]])

    return re.sub(r"{{\s*(\w+)\s*}}", sub, template)
