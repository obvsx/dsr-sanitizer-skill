"""Opt-in LLM variant suggestions for the dictionary terms (spec §7.3a layer 3).

`llm_variants` in `.dsr/settings.toml`:
- `off` (default): nothing is asked;
- `local`: the tool asks an OpenAI-compatible endpoint **on this machine**
  (`llm_endpoint`, e.g. Ollama). Endpoints on other hosts are refused, so the
  terms never leave the machine. 20-second timeout;
- `agent`: `python3 -m dsr_sanitizer variants-prompt` prints the prompt for the agent's own model;
  allowed only after `python3 -m dsr_sanitizer consent llm-variants --yes`.
The model sees dictionary terms only, never a document.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import urllib.error
import urllib.request
from urllib.parse import urlparse

from .find.dictionary import Dictionary

CONSENT_WARNING = ("This sends your dictionary terms to the agent's model provider. "
                   "OK if you have an agreement with them, e.g. an NDA.")
TIMEOUT = 20

PROMPT = """You help a document sanitizer find other ways people write the names below.
For each term, list abbreviations, nicknames, slang, other spellings, transliterations
and common typos that a reader would recognise as the same company, person, place,
department or brand. Do not invent unrelated names.

Answer with JSON only: a list of objects {{"term": <the term exactly as given>,
"variant": <one variant>, "why": <a few words>}}.

Terms (category: term):
{terms}
"""


def build_prompt(dictionary: Dictionary) -> str:
    lines = [f"- {e.category}: {e.term}" for e in dictionary.entries]
    return PROMPT.format(terms="\n".join(lines))


def is_local_endpoint(url: str) -> bool:
    host = urlparse(url).hostname or ""
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def parse_variants(content: str) -> list[dict]:
    m = re.search(r"\[.*\]", content, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return []
    out = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict) and item.get("term") and item.get("variant"):
            out.append({"term": str(item["term"]), "variant": str(item["variant"]),
                        "why": str(item.get("why", ""))})
    return out


def local_suggestions(dictionary: Dictionary, endpoint: str, model: str,
                      timeout: float = TIMEOUT) -> tuple[list[dict], str | None]:
    """(variants, notice). Never raises: a down or slow endpoint gives a notice."""
    if not dictionary.entries:
        return [], None
    if not is_local_endpoint(endpoint):
        return [], ("local LLM variant suggestions skipped: the endpoint is not on this machine "
                    "(only localhost/127.0.0.1 is allowed)")
    body = json.dumps({
        "model": model, "temperature": 0,
        "messages": [{"role": "user", "content": build_prompt(dictionary)}],
    }).encode("utf-8")
    req = urllib.request.Request(endpoint, data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
        reason = "timed out" if "timed out" in str(exc).lower() or isinstance(
            exc, (socket.timeout, TimeoutError)) else "endpoint not reachable"
        return [], f"local LLM variant suggestions skipped: {reason}"
    except (KeyError, IndexError, ValueError, json.JSONDecodeError):
        return [], "local LLM variant suggestions skipped: unexpected answer from the endpoint"
    return parse_variants(content), None
