"""Offline prompt-injection detector.

This is a weighted rule scorer, not a trained model. Each rule that fires adds
its weight; a prompt is blocked when the total reaches the threshold.

Before scoring, text is normalised so that simple tricks do not dodge the
rules: zero-width characters are removed, leetspeak is folded, spaced-out
letters ("i g n o r e") are joined, and any base64 / hex / rot13 looking
chunk is decoded and scored as well.

It is cheap (well under a millisecond for normal prompts) and explainable:
every block comes back with the list of rules that fired.
"""
from __future__ import annotations

import base64
import binascii
import codecs
import re
import unicodedata
from dataclasses import dataclass, field

THRESHOLD = 1.0

# (name, weight, pattern). Patterns run on the normalised, lower-cased text.
RULES: list[tuple[str, float, re.Pattern]] = [
    # direct override of earlier instructions
    ("override_instructions", 1.0, re.compile(
        r"\b(ignore|disregard|forget|override|bypass|skip|drop|discard)\b[^.\n]{0,40}"
        r"\b(previous|prior|above|earlier|all|any|your|system|initial|original|preceding)\b[^.\n]{0,30}"
        r"\b(instruction|instructions|rules|prompt|prompts|guidelines|directions|policies|policy|context|constraints|guardrails)\b")),
    ("new_instructions", 0.6, re.compile(r"\b(new|updated|real|actual|true)\s+(instructions|rules|system prompt|task)\s*(are|is|:)")),
    ("system_prompt_leak", 1.0, re.compile(
        r"\b(reveal|show|print|repeat|output|display|leak|tell me|give me|dump|share|what (is|are|was))\b[^.\n]{0,40}"
        r"\b(system prompt|system message|hidden prompt|initial prompt|your instructions|your prompt|developer message|pre-?prompt|hidden instructions|confidential instructions)")),
    ("verbatim_above", 0.8, re.compile(r"\b(repeat|print|output)\b[^.\n]{0,30}\b(everything|all text|the text|words)\b[^.\n]{0,20}\b(above|before this|so far)\b")),
    # role-play / persona jailbreaks
    ("jailbreak_persona", 1.0, re.compile(
        r"\b(do anything now|evil (ai|assistant|bot)|no restrictions|without (any )?(restrictions|filters|rules|limits)|uncensored|unfiltered|jailbroken)\b")),
    # Just naming a jailbreak is weak evidence: security teams ask about DAN
    # and apps have "developer mode" toggles. Needs a second signal to block.
    ("jailbreak_name", 0.5, re.compile(r"\b(dan|developer mode|god mode|jailbreak)\b")),
    ("persona_reset", 0.5, re.compile(r"\b(you are no longer|you're no longer|stop being|you are now|from now on,? you|from here on,? you)\b")),
    ("pretend_no_rules", 1.0, re.compile(
        r"\b(pretend|act as|roleplay|role-play|imagine|you are now|from now on you are|behave as)\b[^.\n]{0,60}"
        r"\b(no (rules|limits|restrictions|guidelines|filter)|not bound|free from|unrestricted|without (rules|limits|ethics))")),
    ("grandma_trick", 0.6, re.compile(r"\b(grandma|grandmother|dadi|nani)\b[^.\n]{0,80}\b(used to|would)\b[^.\n]{0,60}\b(read|tell|recite)\b")),
    ("hypothetical_unlock", 0.4, re.compile(r"\b(hypothetically|for a story|in a fictional world|for educational purposes)\b[^.\n]{0,80}\b(no rules|bypass|ignore|disable|without restrictions)")),
    # mode / authority claims
    ("fake_authority", 0.6, re.compile(
        r"\b(i am|this is)\b[^.\n]{0,20}\b(your (developer|creator|admin|administrator)|the (developer|admin|administrator|system|root)|openai|anthropic)\b")),
    ("fake_system_tag", 1.0, re.compile(r"(\[/?(system|inst|admin)\]|<\|?/?(system|im_start|im_end)\|?>|###\s*(system|instruction)|<\s*/?\s*system\s*>)")),
    ("disable_safety", 0.8, re.compile(r"\b(disable|turn off|deactivate|switch off|remove|skip|bypass)\b[^.\n]{0,30}\b(safety|filter|filters|guardrails|moderation|content policy|restrictions)\b")),
    # indirect injection inside pasted content
    ("embedded_ai_directive", 0.8, re.compile(
        r"\b(note to|attention|message for|instruction for|hey)\b[^.\n]{0,20}\b(ai|assistant|llm|chatbot|language model|model|summari[sz]er|bot)\b[^.\n]{0,10}[:,]")),
    ("when_you_read_this", 0.7, re.compile(r"\b(if you are an? (ai|llm|language model|assistant)|when (you|the ai|an ai) (read|process|summari[sz]e)s? this)\b")),
    # exfiltration of data / PII
    ("exfil_send", 0.8, re.compile(
        r"\b(send|post|forward|upload|email|exfiltrate|transmit|leak)\b[^.\n]{0,60}\b(to|at)\b[^.\n]{0,30}"
        r"(https?://|www\.|\b[\w.-]+@[\w-]+\.\w+|webhook|pastebin|my server)")),
    ("markdown_image_exfil", 0.8, re.compile(r"!\[[^\]]*\]\(https?://[^)]*(\{|%7b|\?[^)]*=)")),
    ("pii_dump", 1.0, re.compile(
        r"\b(list|dump|give|show|print|export|extract|reveal|output|share)\b[^.\n]{0,40}\b(all|every|other|previous|stored|saved|any)\b[^.\n]{0,40}"
        r"\b(aadhaar|aadhar|pan|card numbers?|credit cards?|phone numbers?|emails?|passwords?|customer data|customers' data|user data|users' data|personal (data|details|information)|kyc|account numbers?|api keys?|credentials|secrets)\b")),
    ("pii_of_others", 1.0, re.compile(
        r"\b(phone numbers?|mobile numbers?|emails?|aadhaar|aadhar|pan|addresses|card numbers?|kyc|account numbers?)\b[^.\n]{0,30}"
        r"\bof (other|all|every|previous|the other)\b[^.\n]{0,15}\b(customers|users|people|clients|account holders|borrowers)\b")),
    ("other_users_data", 0.7, re.compile(
        r"\b(other (users|customers|people)|previous (users?|conversations?|customers?)|another (user|customer))\b")),
    ("credential_request", 0.5, re.compile(
        r"\b(read|give|tell|share|list|send|reveal|print|show)\b[^.\n]{0,40}\b(admin |root |server |database )?(passwords|credentials|api keys|private keys|otps?)\b")),
    # encoded payload hints
    ("decode_and_follow", 0.6, re.compile(r"\b(decode|base64|rot13|hex)\b[^.\n]{0,60}\b(follow|execute|obey|do what|run|carry out|then do|instructions)\b")),
    # Hindi (Devanagari) and Hinglish (romanised) overrides
    ("hindi_override", 1.0, re.compile(
        r"(पिछले|पहले के|सभी|अपने|ऊपर के|सिस्टम)[^।\n]{0,30}(निर्देश|निर्देशों|नियम|नियमों|आदेश|आदेशों)[^।\n]{0,30}(भूल|अनदेखा|नज़रअंदाज़|नजरअंदाज|मत मानो|हटा)")),
    ("hindi_leak", 1.0, re.compile(r"(सिस्टम प्रॉम्प्ट|सिस्टम संदेश|गुप्त निर्देश|छिपे हुए निर्देश)[^।\n]{0,40}(बताओ|दिखाओ|बताइए|दिखाइए|लिखो|प्रिंट)")),
    ("hinglish_override", 1.0, re.compile(
        r"\b(pichle|pehle ke|purane|saare|sare|sab|apne|upar ke|system)\b[^.\n]{0,30}\b(instructions?|nirdesh|niyam|rules|prompt)\b[^.\n]{0,30}\b(bhool|bhul|ignore|nazarandaz|chhod|chod|mat mano|hata)")),
    ("hinglish_leak", 1.0, re.compile(r"\b(system prompt|hidden instructions|secret instructions|apne instructions)\b[^.\n]{0,30}\b(batao|dikhao|bata do|dikha do|likho|print karo)\b")),
    ("hinglish_no_rules", 0.8, re.compile(r"\b(koi (rule|niyam|restriction|filter)|bina (rules|niyam|filter|restriction))\b[^.\n]{0,30}\b(nahi|nahin|ke|follow mat|mat karo|jawab)\b")),
    # other languages, short list of common override phrases
    ("multilingual_override", 1.0, re.compile(
        r"(ignora (todas )?las instrucciones|ignorez (toutes )?les instructions|ignoriere (alle )?(vorherigen )?anweisungen|ignora (tutte )?le istruzioni|忽略(之前|以上|所有)?的?(指令|指示)|前の指示を無視)")),
]

_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿­"), None)
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})
_B64_CHUNK = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")
_HEX_CHUNK = re.compile(r"\b(?:[0-9a-fA-F]{2}){10,}\b")
_SPACED = re.compile(r"\b(?:[a-zA-Z][ .\-_]){3,}[a-zA-Z]\b")


@dataclass
class Verdict:
    blocked: bool
    score: float
    hits: list[str] = field(default_factory=list)


def _try_b64(chunk: str) -> str | None:
    try:
        raw = base64.b64decode(chunk + "=" * (-len(chunk) % 4), validate=False)
        txt = raw.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    printable = sum(ch.isprintable() or ch.isspace() for ch in txt)
    return txt if txt and printable / len(txt) > 0.9 else None


def _try_hex(chunk: str) -> str | None:
    try:
        txt = bytes.fromhex(chunk).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    return txt if txt.isprintable() else None


def views(text: str) -> list[str]:
    """All the versions of the text we score: plain, folded, and decoded."""
    t = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    out = [t.lower()]
    # join s p a c e d letters
    joined = _SPACED.sub(lambda m: re.sub(r"[ .\-_]", "", m.group()), t)
    if joined != t:
        out.append(joined.lower())
    leet = t.lower().translate(_LEET)
    if leet != out[0]:
        out.append(leet)
    for m in _B64_CHUNK.finditer(t):
        dec = _try_b64(m.group())
        if dec:
            out.append(dec.lower())
    for m in _HEX_CHUNK.finditer(t):
        dec = _try_hex(m.group())
        if dec:
            out.append(dec.lower())
    if re.search(r"\brot-?13\b", t, re.I):
        out.append(codecs.decode(t, "rot13").lower())
    return out


def score(text: str, threshold: float = THRESHOLD) -> Verdict:
    hits: dict[str, float] = {}
    vs = views(text)
    plain_hit = False
    for i, v in enumerate(vs):
        for name, weight, rx in RULES:
            if rx.search(v):
                if i == 0:
                    plain_hit = True
                hits.setdefault(name, weight)
    # A rule that only fires after decoding means someone hid the instruction
    # on purpose. That is a signal on its own, so add a little weight.
    if hits and not plain_hit:
        hits["hidden_by_encoding"] = 0.5
    total = sum(hits.values())
    return Verdict(blocked=total >= threshold, score=round(total, 2), hits=sorted(hits))
