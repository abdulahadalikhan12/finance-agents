"""Thin wrapper around any OpenAI-compatible chat endpoint.

Configured with OPENAI_BASE_URL, OPENAI_API_KEY and MODEL. If no key is set
(or the call fails) `chat` returns None and callers use their deterministic
fallback, so the whole repo runs offline.
"""
import json
import os
import re
import sys

_disabled = False  # set after the first failed call so a bad key does not stall the run


def llm_enabled() -> bool:
    return bool(os.getenv("OPENAI_API_KEY")) and not _disabled


def chat(system: str, user: str, temperature: float = 0.2) -> str | None:
    if not llm_enabled():
        return None
    try:
        from openai import OpenAI

        client = OpenAI(base_url=os.getenv("OPENAI_BASE_URL") or None, timeout=30)
        resp = client.chat.completions.create(
            model=os.getenv("MODEL", "gpt-4o-mini"),
            temperature=temperature,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        )
        return resp.choices[0].message.content
    except Exception as exc:  # network, auth, bad model name...
        global _disabled
        _disabled = True
        print(f"[llm] call failed, using offline fallback for the rest of the run: {exc}", file=sys.stderr)
        return None


def chat_json(system: str, user: str) -> dict | None:
    """Ask for a JSON object; return None if there is no LLM or the reply is not JSON."""
    text = chat(system, user, temperature=0)
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.S)
    try:
        return json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        return None
