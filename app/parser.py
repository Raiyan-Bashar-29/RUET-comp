"""Deterministic (no-LLM) parser for the desk's English rules (Rule Language §1.7).

Used when the LLM is unavailable or fails. It relies on the conventions the desk always keeps:
numbers in digits, open text in double quotes, fixed comparator words ("X or more", "at least X",
"no more than X", "more than X", "less than X", "is not equal to", "is one of", "is none of",
"contains any of these, ignoring case", "is missing or null"), explicit grouping words
("both ... and", "either ... or", "all of these:", "any one of these:", "N things:",
"it is not the case that"), and features named by their full meaning.

parse_condition(text) -> condition tree. Parts it cannot link to a keyword become
"UNKNOWN:..." facts, which read as missing (the spec's rule for undefined things).
"""
import re

from .keywords import FEATURES, OUT4

# ---------------------------------------------------------------- masking helpers

QUOTE_RE = re.compile(r'"([^"]*)"|“([^”]*)”')
NUM = r"-?\d+"

KIND = (r"(?:an?\s+)?(?:failed\s+|successful\s+|earlier\s+)?(?:transfers?|mfs\s+cash-?\s?outs?|cash-?\s?outs?|"
        r"card\s+payments?|bill\s+payments?|log-?\s?ins?|password\s+resets?|sim\s+swaps?|device\s+changes?)")
KINDLIST_RE = re.compile(rf"{KIND}(?:\s*,\s*{KIND})*\s*,?\s+(?:or|and)\s+{KIND}")

STOP_FIRST = {"the", "it", "its", "it's", "this", "that", "a", "an", "their", "they", "customer", "account",
              "payee", "amount", "and", "or", "if", "when", "then", "either", "both", "all", "any", "is"}

ENUMS = {
    # rails
    "npsb": "NPSB", "beftn": "BEFTN", "rtgs": "RTGS", "internal": "INTERNAL",
    # segments
    "student": "STUDENT", "students": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS",
    "elderly": "ELDERLY", "expat family": "EXPAT_FAMILY", "expat families": "EXPAT_FAMILY",
    "expat_family": "EXPAT_FAMILY", "general": "GENERAL",
    # entry modes
    "online": "ONLINE", "pos": "POS", "point of sale": "POS",
    # verdicts
    "fraud": "FRAUD", "legit": "LEGIT", "legitimate": "LEGIT",
}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
EVENT_TYPES = {
    "login": "LOGIN", "device change": "DEVICE_CHANGE", "sim swap": "SIM_SWAP",
    "password reset": "PASSWORD_RESET", "beneficiary add": "BENEFICIARY_ADD", "transfer": "TRANSFER",
    "mfs cash-out": "MFS_CASHOUT", "card payment": "CARD_TXN", "bill payment": "BILL_PAY",
    "salary credit": "SALARY_CREDIT", "incoming remittance": "REMITTANCE_IN", "analyst verdict": "ANALYST_VERDICT",
}


class Ctx:
    def __init__(self):
        self.quotes = []
        self.masks = []

    def mask(self, s, tag):
        self.masks.append(s)
        return f" {tag}{len(self.masks) - 1}x "

    def unmask(self, s):
        for _ in range(4):
            s2 = re.sub(r"(?:paren|kinds|vlist)(\d+)x", lambda m: self.masks[int(m.group(1))], s)
            if s2 == s:
                break
            s = s2
        return s


def _quote_sub(ctx):
    def f(m):
        ctx.quotes.append(m.group(1) if m.group(1) is not None else m.group(2))
        return f" qq{len(ctx.quotes) - 1}x "
    return f


OUTCOME_RES = [
    r"(?:then\s+)?(?:approve|hold|decline)\s+it(?:\s+for\s+(?:the\s+)?analysts)?",
    r"(?:as\s+(?:an?\s+)?(?:account\s+takeover|mule\s+activity|social\s+engineering\s+scam|card\s+testing|"
    r"dormant\s+reactivation)|with\s+no\s+fraud\s+reason)",
    r"(?:and\s+)?freeze\s+the\s+account",
    r"(?:and\s+)?(?:don'?t|do\s+not)\s+check\s+any\s+further\s+rules?",
    r"(?:and\s+)?keep\s+checking\s+the\s+rest",
    r"once\s+(?:that|this|it)\s+matches",
    r"(?:in\s+that\s+case|when\s+that\s+happens|if\s+so)",
]
NOISE_RES = [
    r"\(?\s*both\s+ends\s+(?:of\s+the\s+window\s+)?included\s*\)?",
    r"on\s+top\s+of\s+(?:both\s+of\s+)?(?:those|that|these|them)",
    r"come\s+together", r"at\s+the\s+same\s+time", r"all\s+hold", r"are\s+(?:all\s+)?true",
    r"all\s+of\s+(?:the\s+)?following", r"the\s+following",
]


def _prepare(text, ctx):
    s = text.replace("’", "'").replace("‘", "'")
    s = QUOTE_RE.sub(_quote_sub(ctx), s)
    s = s.lower()
    s = re.sub(r"\s+", " ", s)
    for r in OUTCOME_RES:
        s = re.sub(r, " | ", s)
    for r in NOISE_RES:
        s = re.sub(r, " ", s)
    # empty lists / groups
    s = re.sub(r"(?:is\s+)?(none|one)\s+of\s+an\s+empty\s+list(?:\s+of\s+values)?(?:\s*,?\s*which\s+is\s+(?:never|always)\s+true)?",
               lambda m: " is " + m.group(1) + " of " + ctx.mask("[]", "vlist"), s)
    s = re.sub(r"contains\s+any\s+of\s+an\s+empty\s+list(?:\s+of\s+values)?(?:\s*,?\s*(?:ignoring\s+case)?)?(?:\s*,?\s*which\s+is\s+(?:never|always)\s+true)?",
               lambda m: " contains " + ctx.mask("[]", "vlist"), s)
    s = re.sub(r"all\s+of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+(?:are|is)\s+met)?(?:\s*,?\s*which\s+is\s+(?:always|never)\s+true)?",
               " emptyallx ", s)
    s = re.sub(r"any\s+(?:one\s+)?of\s+an\s+empty\s+list\s+of\s+conditions(?:\s+(?:are|is)\s+met)?(?:\s*,?\s*which\s+is\s+(?:always|never)\s+true)?",
               " emptyanyx ", s)
    # parentheses
    for _ in range(3):
        s = re.sub(r"\(([^()]*)\)", lambda m: ctx.mask("(" + m.group(1) + ")", "paren"), s)
    # value lists after list operators
    item = (r"(?:qq\d+x|-?\d+|true|false|null|(?:the\s+(?:number|string)\s+(?:-?\d+|qq\d+x))|"
            r"(?!(?:" + "|".join(sorted(STOP_FIRST)) + r")\b)[a-z0-9_+\-]+(?:\s(?!(?:and|or|the|it|is|of|in|on)\b)[a-z_\-]+)?)")
    list_re = re.compile(
        rf"(\b(?:is\s+)?(?:none|one)\s+of(?:\s+these)?:?|\bcontains\s+any\s+of\s+these(?:\s+words)?\s*,?\s*(?:ignoring\s+case)?\s*:?)"
        rf"\s*({item}(?:\s*,\s*{item})*(?:\s*,?\s*(?:and|or)\s+{item})?)")
    def _lst(m):
        head = m.group(1)
        word = "contains" if head.lstrip().startswith("contains") else ("is none of" if "none" in head else "is one of")
        return f" {word} " + ctx.mask(m.group(2), "vlist")
    s = list_re.sub(_lst, s)
    # kind lists ("transfers or logins", "transfers, mfs cash-outs, card payments or bill payments")
    s = KINDLIST_RE.sub(lambda m: ctx.mask(m.group(0), "kinds"), s)
    # comparator words that contain and/or
    s = re.sub(r"\bor\s+more\b", " ormorex ", s)
    s = re.sub(r"\bor\s+less\b", " orlessx ", s)
    s = re.sub(r"\bor\s+(?:older|above)\b", " ormorex ", s)
    s = re.sub(r"\bis\s+missing\s+or\s+null\b|\bis\s+null\s+or\s+missing\b|\bis\s+missing\b", " ismissingx ", s)
    s = re.sub(r"\bmissing\s+or\s+null\b", " ismissingx ", s)
    return s


# ---------------------------------------------------------------- tokenising and grouping

SEP_RE = re.compile(
    r"(\bit\s+is\s+not\s+the\s+case\s+that\b|\bit'?s\s+not\s+the\s+case\s+that\b|\bnot\s+the\s+case\s+that\b"
    r"|\beither\b|\bboth\b|\ball\s+of\s+these(?:\s+(?:things|conditions))?\b\s*:?"
    r"|\bany\s+(?:one\s+)?of\s+these(?:\s+(?:things|conditions))?\b\s*:?"
    r"|\b(?:two|three|four|five|six|seven|\d+)\s+(?:things|conditions)\b\s*:?"
    r"|\band\b|\bor\b|[,;:.|])")
WORDNUM = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}


def _tokens(s):
    out = []
    for part in SEP_RE.split(s):
        if part is None:
            continue
        p = part.strip()
        if not p:
            continue
        if re.fullmatch(r"(?:it\s+is\s+|it'?s\s+)?not\s+the\s+case\s+that", p):
            out.append(("NOT",))
        elif p == "either":
            out.append(("OPEN", "any", 2))
        elif p == "both":
            out.append(("OPEN", "all", 2))
        elif p.startswith("all of these"):
            out.append(("OPEN", "all", None))
        elif p.startswith("any"):
            out.append(("OPEN", "any", None))
        elif re.match(r"(?:two|three|four|five|six|seven|\d+)\s+(?:things|conditions)", p):
            w = p.split()[0]
            out.append(("OPEN", "all", WORDNUM.get(w) or int(w)))
        elif p == "and":
            out.append(("CONN", "all"))
        elif p == "or":
            out.append(("CONN", "any"))
        elif p in (",", ";", ":"):
            out.append(("CONN", "comma"))
        elif p in (".", "|"):
            out.append(("CONN", "stop"))
        else:
            out.append(("TEXT", p))
    return out


class _Stream:
    def __init__(self, items):
        self.items = items
        self.i = 0

    def peek(self):
        return self.items[self.i] if self.i < len(self.items) else None

    def take(self):
        it = self.peek()
        self.i += 1
        return it


OP_HINT = re.compile(r"ismissingx|vlist\d+x|ormorex|orlessx|\b(?:at\s+least|at\s+most|no\s+more\s+than|more\s+than|less\s+than|"
                     r"fewer\s+than)\s+-?\d|qq\d+x|\b(?:true|false|null)\b|\bequals?\b|equal\s+to|other\s+than|emptyallx|emptyanyx")


def _has_op(s, ctx):
    return bool(OP_HINT.search(s)) or _assertion(ctx.unmask(s)) is not None


def _join_split_leaves(tokens, ctx):
    """'the number of ... this event, counting this one too, is 3 or more' -> one TEXT."""
    out = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t[0] == "TEXT" and not _has_op(t[1], ctx) and re.search(r"\d|\bnumber\b|\bsum\b|\blargest\b", t[1]):
            text = t[1]
            j = i + 1
            while (j + 1 < len(tokens) and tokens[j] == ("CONN", "comma") and tokens[j + 1][0] == "TEXT"
                   and not _has_op(text, ctx)):
                text = text + " , " + tokens[j + 1][1]
                j += 2
            if _has_op(text, ctx):
                out.append(("TEXT", text))
                i = j
                continue
        out.append(t)
        i += 1
    # a trailing ", counting this one too" / ", not counting this transfer" belongs to the leaf before it
    merged = []
    k = 0
    while k < len(out):
        t = out[k]
        if (t[0] == "TEXT" and k + 2 < len(out) and out[k + 1] == ("CONN", "comma") and out[k + 2][0] == "TEXT"
                and not _has_op(out[k + 2][1], ctx) and COUNT_CLAUSE.search(out[k + 2][1])):
            merged.append(("TEXT", t[1] + " , " + out[k + 2][1]))
            k += 3
            continue
        merged.append(t)
        k += 1
    return merged


COUNT_CLAUSE = re.compile(r"\bcount|\binclud|\bexclud|\bthis\s+(?:one|transfer|payment|cash-?\s?out|event)\s+(?:too|as\s+well)\b")


def _compact(tokens, ctx, errors):
    """Turn TEXT into LEAF (or drop as noise); merge runs of connectors into one."""
    tokens = _join_split_leaves(tokens, ctx)
    items = []
    pending = []
    for t in tokens:
        if t[0] == "TEXT":
            leaf = parse_leaf(t[1], ctx, errors)
            if leaf is None:
                continue
            if pending:
                items.append(("CONN", _merge(pending)))
                pending = []
            items.append(("LEAF", leaf))
        elif t[0] == "CONN":
            pending.append(t[1])
        else:
            if pending:
                items.append(("CONN", _merge(pending)))
                pending = []
            items.append(t)
    # connectors directly before an opener belong to the outer level; drop leading ones
    while items and items[0][0] == "CONN":
        items.pop(0)
    while items and items[-1][0] == "CONN":
        items.pop()
    return items


def _merge(kinds):
    if "any" in kinds:
        return "any"
    if "all" in kinds:
        return "all"
    return "comma"


def _group(st, kind, count):
    members = []
    while True:
        item = _item(st)
        if item is None:
            break
        members.append(item)
        if count and len(members) >= count:
            break
        nxt = st.peek()
        if nxt is None or nxt[0] != "CONN":
            if nxt is not None and nxt[0] in ("OPEN", "NOT", "LEAF") and (count is None or len(members) < count):
                continue  # missing connector, keep collecting
            break
        c = nxt[1]
        if c == "comma" or kind is None or c == kind:
            if kind is None and c != "comma":
                kind = c
            st.take()
            continue
        if count and len(members) < count:
            st.take()  # "both A, and B" style: tolerate
            continue
        break
    return kind, members


def _item(st):
    t = st.peek()
    if t is None:
        return None
    if t[0] == "NOT":
        st.take()
        inner = _item(st)
        return {"not": inner} if inner is not None else None
    if t[0] == "OPEN":
        st.take()
        kind, members = _group(st, t[1], t[2])
        return {kind: members}
    if t[0] == "LEAF":
        st.take()
        return t[1]
    return None


def _tree(items):
    st = _Stream(items)
    kind, members = _group(st, None, None)
    # anything left over: join it with the top level
    while st.peek() is not None:
        t = st.take()
        if t[0] == "CONN":
            nk = t[1] if t[1] != "comma" else (kind or "all")
            rest = _item(st)
            if rest is None:
                continue
            if kind in (None, nk):
                kind = nk
                members.append(rest)
            else:
                members = [{kind: members}, rest]
                kind = nk
        else:
            st.i -= 1
            rest = _item(st)
            if rest is None:
                st.take()
                continue
            members.append(rest)
    if not members:
        return None
    if len(members) == 1:
        return members[0]
    return {kind or "all": members}


# ---------------------------------------------------------------- leaves

def _value_token(tok, ctx):
    tok = tok.strip()
    m = re.fullmatch(r"(?:the\s+string\s+)?qq(\d+)x", tok)
    if m:
        return ctx.quotes[int(m.group(1))]
    m = re.fullmatch(r"(?:the\s+number\s+)?(-?\d+)", tok)
    if m:
        return int(m.group(1))
    if tok in ("true", "false"):
        return tok == "true"
    if tok == "null":
        return None
    if tok in ENUMS:
        return ENUMS[tok]
    if tok in AGE_BANDS:
        return tok
    if tok.rstrip("s") in ENUMS:
        return ENUMS[tok.rstrip("s")]
    for k, v in EVENT_TYPES.items():
        if tok in (k, k + "s"):
            return v
    return tok.upper()


def _split_list(s, ctx):
    s = ctx.unmask(s).strip()
    if s == "[]":
        return []
    parts = re.split(r"\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or)\s+", s)
    return [_value_token(p, ctx) for p in parts if p.strip()]


CMP_PATTERNS = [
    ("lte", rf"\bno\s+more\s+than\s+({NUM})"), ("lte", rf"\bat\s+most\s+({NUM})"),
    ("gte", rf"\bat\s+least\s+({NUM})"), ("gte", rf"\bno\s+(?:less|fewer)\s+than\s+({NUM})"),
    ("gt", rf"\bmore\s+than\s+({NUM})"), ("lt", rf"\b(?:less|fewer)\s+than\s+({NUM})"),
    ("gte", rf"({NUM})(?:\s+(?:taka|tk|minutes?|ago|times?|days?|hours?|percent|%|or))*\s+ormorex"),
    ("lte", rf"({NUM})(?:\s+(?:taka|tk|minutes?|ago|times?|days?|hours?|percent|%|or))*\s+orlessx"),
]


def _comparators(s):
    found = []
    for op, pat in CMP_PATTERNS:
        for m in re.finditer(pat, s):
            if any(m.start() < e and s0 < m.end() for _, _, s0, e in found):
                continue
            found.append((op, int(m.group(1)), m.start(), m.end()))
    found.sort(key=lambda x: x[2])
    return found


def parse_leaf(chunk, ctx, errors):
    s = chunk.strip()
    if not s:
        return None
    if "emptyallx" in s:
        return {"all": []}
    if "emptyanyx" in s:
        return {"any": []}
    full = ctx.unmask(s)
    filters = set()

    # ----- operator and value
    op = value = None
    rest = s
    m = re.search(r"\bismissingx\b", s)
    if m:
        op, value = "is_missing", None
        rest = s[:m.start()]
    if op is None:
        m = re.search(r"\b(is\s+)?(none|one)\s+of(?:\s+these)?:?\s+vlist(\d+)x", s)
        if m:
            op = "not_in" if m.group(2) == "none" else "in"
            value = _split_list(ctx.masks[int(m.group(3))], ctx)
            rest = s[:m.start()]
    if op is None:
        m = re.search(r"\bcontains\b.*?vlist(\d+)x", s)
        if m:
            op = "contains_any"
            value = [v if isinstance(v, str) else str(v) for v in _split_list(ctx.masks[int(m.group(1))], ctx)]
            rest = s[:m.start()]
    if op is None:
        m = re.search(r"\b(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than|isn't\s+equal\s+to|does\s+not\s+equal|doesn't\s+equal)\s+"
                      r"((?:the\s+(?:number|string)\s+)?(?:qq\d+x|-?\d+)|true|false|null|[a-z0-9_+\-]+(?:\s[a-z]+)?)", s)
        if m and not re.match(r"(?:the|a|an|in|on|from)\b", m.group(1)):
            op, value = "neq", _value_token(m.group(1), ctx)
            rest = s[:m.start()]
    if op is None:
        cmps = _comparators(s)
        if len(cmps) > 1:
            keep = []
            for c in cmps:
                if c[0] == "gte" and c[1] == 10000:
                    filters.add("big")
                elif c[0] == "lte" and c[1] == 100:
                    filters.add("small")
                else:
                    keep.append(c)
            if len(keep) == 1:
                cmps = keep
            else:
                cmps = cmps[-1:]
                filters.discard("big" if cmps[0][1] == 10000 else "")
                filters.discard("small" if cmps[0][1] == 100 else "")
        if cmps:
            o, v, a, b = cmps[0]
            # age band: "aged 60 or more"
            if re.search(r"\baged?\b|\bage\b|\byears?\b", s) and o == "gte" and v == 60:
                return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}
            op, value = o, v
            rest = s[:a] + " " + s[b:]
    if op is None:
        m = re.search(r"\b(?:equals|is\s+equal\s+to|is\s+exactly|is|was|are)\s+"
                      r"((?:the\s+(?:number|string)\s+)?(?:qq\d+x|-?\d+)|true|false|null)\b", s)
        if m:
            op, value = "eq", _value_token(m.group(1), ctx)
            rest = s[:m.start()] + " " + s[m.end():]
    if op is None:
        m = re.search(r"qq(\d+)x", s)
        if m:
            op, value = "eq", ctx.quotes[int(m.group(1))]
            rest = s[:m.start()]

    # ----- assertions (no explicit operator)
    if op is None:
        a = _assertion(full)
        if a:
            return a
        if re.search(r"\d", s):
            errors.append(f"no operator: {full}")
            return {"fact": "UNKNOWN:" + full[:60], "op": "eq", "value": True}
        return None  # noise ("if", "then", ...)

    # ----- enum-valued equality said in words
    rest_full = ctx.unmask(rest)
    fact = _fact(rest_full, full, op, value, filters)
    if fact is None:
        errors.append(f"no fact: {full}")
        fact = "UNKNOWN:" + rest_full.strip()[:60]
    if fact == "event.customer.age_band" and isinstance(value, int):
        value = str(value)
    return {"fact": fact, "op": op, "value": value}


def _assertion(t):
    """Boolean/enum conditions stated without an operator word."""
    neg = bool(re.search(r"\b(?:not|never|no longer|outside|away from|isn't|wasn't|didn't|did not)\b", t))
    if re.search(r"never\s+(?:been\s+)?paid\s+before|(?:payee|it)\s+(?:is|was)\s+new\b|new\s+payee|first\s+time\s+(?:paying|they\s+pay)", t):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.search(r"(?:has|have|had)\s+(?:already\s+)?paid\s+(?:this\s+payee\s+)?before", t):
        return {"fact": "counterparty.is_new", "op": "eq", "value": False}
    if re.search(r"confirmed.*fraudster|confirmed\s+(?:as\s+)?fraud", t):
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": not neg}
    if re.search(r"home\s+(?:city|district|area|geo|place)|usual\s+(?:city|district|place)", t) and not re.search(r"qq\d+x", t):
        return {"fact": "txn.geo_is_home", "op": "eq", "value": not neg}
    if re.search(r"\blog-?\s?in\b", t) and re.search(r"fail|unsuccessful|did\s+not\s+work|didn't\s+work", t):
        return {"fact": "event.success", "op": "eq", "value": False}
    if re.search(r"\blog-?\s?in\b", t) and re.search(r"succeed|successful|worked", t):
        return {"fact": "event.success", "op": "eq", "value": not neg}
    m = re.search(r"\b(?:sent|made|paid|goes|went|over|by|via|through|on)\s+(?:the\s+)?(npsb|beftn|rtgs|internal)\b", t)
    if m:
        return {"fact": "event.rail", "op": "eq", "value": ENUMS[m.group(1)]}
    m = re.search(r"\b(students?|salaried|business|elderly|expat\s+famil(?:y|ies)|general)\s+(?:customers?|segment)", t) or \
        re.search(r"segment\s+(?:is\s+)?(students?|salaried|business|elderly|expat\s+famil(?:y|ies)|general)", t)
    if m:
        w = m.group(1).replace("families", "family")
        return {"fact": "event.customer.segment", "op": "eq", "value": ENUMS.get(w, ENUMS.get(w.rstrip("s")))}
    m = re.search(r"aged?\s+(\d+)\s*(?:-|to)\s*(\d+)", t)
    if m and f"{m.group(1)}-{m.group(2)}" in AGE_BANDS:
        return {"fact": "event.customer.age_band", "op": "eq", "value": f"{m.group(1)}-{m.group(2)}"}
    if re.search(r"\bonline\b", t) and re.search(r"card|entry|used|payment", t):
        return {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"}
    if re.search(r"point\s+of\s+sale|\bpos\b", t):
        return {"fact": "event.entry_mode", "op": "eq", "value": "POS"}
    m = re.search(r"verdict\s+(?:is|was|says)?\s*(fraud|legit)", t)
    if m:
        return {"fact": "event.verdict", "op": "eq", "value": m.group(1).upper()}
    m = re.search(r"\b(?:the\s+event|this\s+event|it|this|the\s+payment)\s+(?:is|was)\s+(?:an?\s+)?"
                  r"(card\s+payment|transfer|mfs\s+cash-?\s?out|bill\s+payment|login|sim\s+swap|device\s+change|"
                  r"password\s+reset|beneficiary\s+add|salary\s+credit|incoming\s+remittance|analyst\s+verdict)\b", t)
    if m:
        word = re.sub(r"\s+", " ", m.group(1)).replace("cashout", "cash-out").replace("cash out", "cash-out")
        if word in EVENT_TYPES:
            return {"fact": "event.type", "op": "eq", "value": EVENT_TYPES[word]}
    return None


# ---------------------------------------------------------------- fact linking

def _types(t):
    found = set()
    if re.search(r"outgoing\s+payments?", t):
        found |= set(OUT4)
    if re.search(r"\btransfers?\b|\bsent\s+(?:money|transfers?)|\bsend", t):
        found.add("TRANSFER")
    if re.search(r"cash-?\s?outs?|cashouts?", t):
        found.add("MFS_CASHOUT")
    if re.search(r"card\s+(?:payments?|transactions?|txns?)|paid\s+(?:with|by)\s+(?:the|this)\s+card|uses?\s+of\s+(?:the|this)\s+card", t):
        found.add("CARD_TXN")
    if re.search(r"bill\s+payments?|bills?\s+paid|paid\s+(?:a\s+)?bills?", t):
        found.add("BILL_PAY")
    if re.search(r"log-?\s?ins?|logged\s+in|log\s+in", t):
        found.add("LOGIN")
    if re.search(r"password\s+(?:was\s+)?reset|resets?\b", t):
        found.add("PASSWORD_RESET")
    if re.search(r"\bsim\b", t):
        found.add("SIM_SWAP")
    if re.search(r"device\s+changes?|changed\s+(?:their\s+|the\s+)?device|moved\s+.*device|new\s+device|switched\s+devices?", t):
        found.add("DEVICE_CHANGE")
    return found


def _key(t):
    if re.search(r"(?:same|this|that)\s+payee|to\s+(?:this|the\s+same)\s+(?:payee|account)|payee\s+account|receiving\s+account|into\s+this\s+payee", t):
        return "payee"
    if re.search(r"(?:same|this|that)\s+card|\bthe\s+card\b", t):
        return "card"
    if re.search(r"(?:same|this|that)\s+device|\bon\s+(?:the|this)\s+device|\bfrom\s+(?:the|this)\s+device", t):
        return "device"
    if re.search(r"(?:same|this|that|the|their|own)\s+account\b|\baccount\s+has\b|\baccount\s+(?:already\s+)?(?:made|sent)", t):
        return "account"
    if re.search(r"customer|\bthey\b|\btheir\b", t):
        return "customer"
    return None


def _filters(t):
    f = set()
    if re.search(r"fail|unsuccessful|did\s+not\s+work|didn't\s+work", t):
        f.add("failed")
    if re.search(r"successful(?:ly)?\b|succeed|\bworked\b", t) and "unsuccessful" not in t:
        f.add("succeeded")
    if re.search(r"never\s+(?:been\s+)?paid\s+before|new\s+payees?|first[- ]seen", t):
        f.add("new_payee")
    return f


FILTER_NAME = {"_failed": "failed", "_succeeded": "succeeded", "_big": "big", "_small": "small", "_new_payee": "new_payee"}


def _feature(t, op, value, filters):
    window = None
    m = re.search(r"(?:in\s+the\s+|in\s+|within\s+the\s+|during\s+the\s+)?(?:last|past)\s+(\d+)\s+minutes|(\d+)\s+minutes\s+(?:before|leading\s+up|prior)", t)
    if m:
        window = int(m.group(1) or m.group(2))
    agg = None
    if re.search(r"\b(?:different|distinct|unique|separate)\b", t):
        agg = "distinct"
    elif re.search(r"\b(?:sum|total|added\s+up|altogether|combined|in\s+all)\b", t):
        agg = "sum"
    elif re.search(r"\b(?:largest|biggest|highest|maximum|max|single\s+largest)\b", t):
        agg = "max"
    elif window is None and re.search(r"minutes?\s+ago|minutes?\s+since|minutes?\s+(?:have\s+)?passed|since\s+(?:the|their|its|this)|how\s+long|\bago\b|\bminutes?\b", t):
        agg = "mins_since"
    elif window is None and re.search(r"\bmemo\b|\bmethod\b|how\s+.*reset|new\s+device\b|which\s+device|device\s+they\s+(?:moved|switched)", t) and \
            re.search(r"\b(?:latest|last|most\s+recent|previous)\b", t):
        agg = "latest"
    elif window is not None:
        agg = "count"
    if agg is None:
        return None
    types = _types(t)
    key = _key(t)
    filt = set(filters) | _filters(t)
    excl = bool(re.search(r"\bnot\s+counting|\bwithout\s+(?:counting\s+)?this|\bexcluding\s+this|\bdoes\s*n[o']?t\s+count|"
                          r"\bis\s+not\s+counted|\bisn't\s+counted|\bnot\s+including\s+this|\bother\s+than\s+this\s+one", t))
    incl = not excl and bool(re.search(
        r"count(?:ing)?\s+this\s+(?:one|transfer|payment|cash-?\s?out|event)|this\s+one\s+(?:too|included|counts|as\s+well)|including\s+this|"
        r"(?:current|this)\s+(?:event|one|transfer|payment|cash-?\s?out|card\s+payment)\s+(?:also\s+)?(?:counts|included|too|as\s+well)|"
        r"also\s+counts|along\s+with\s+this|plus\s+this|together\s+with\s+this|this\s+(?:transfer|payment|cash-?\s?out|one)\s+included", t))
    field = None
    if agg == "distinct":
        if re.search(r"agents?", t):
            field = ("agent_id",)
        elif re.search(r"devices?", t) and not re.search(r"(?:same|this)\s+device", t):
            field = ("device_id",)
        elif re.search(r"customers?|people|persons?", t):
            field = ("customer", "id")
        elif re.search(r"accounts?|senders?|payers?", t):
            field = ("account_id",)
    elif agg == "latest":
        if "memo" in t:
            field = ("memo",)
        elif re.search(r"method|how\s+.*reset", t):
            field = ("method",)
        elif "device" in t:
            field = ("new_device_id",)
    best = []
    for name, spec in FEATURES.items():
        if spec["agg"] != agg:
            continue
        if window is not None and spec["window"] != window:
            continue
        if agg in ("count", "sum", "max", "distinct") and window is None:
            continue
        score = 0
        st = set(spec["types"])
        if types:
            if st == types:
                score += 6
            elif st & types:
                score += 2 - len(st ^ types) * 0.5
            else:
                score -= 6
        if key is not None:
            score += 3 if spec["key"] == key else -3
        sf = FILTER_NAME.get(spec["filter"].__name__) if spec["filter"] else None
        if sf:
            score += 4 if sf in filt else -4
        elif filt & {"failed", "succeeded", "big", "small", "new_payee"}:
            score -= 2
        if spec["include_current"]:
            score += 2 if incl else -2
        elif incl:
            score -= 2
        if field is not None and spec["field"] is not None:
            score += 3 if tuple(spec["field"]) == field else -3
        best.append((score, name))
    if not best:
        return None
    best.sort(reverse=True)
    if len(best) > 1 and best[0][0] == best[1][0]:
        return None
    if best[0][0] < 0:
        return None
    return best[0][1]


UNIT_FACTS = {"counterparty.first_seen_days", "counterparty.mins_since_beneficiary_add", "txn.amount_pct_of_monthly_avg"}

EVENT_FIELD_PATTERNS = [
    ("counterparty.first_seen_days", r"(?:days?\s+ago|how\s+many\s+days).*first\s+paid|first\s+paid.*days?\s+ago|days\s+since\s+.*first\s+paid"),
    ("counterparty.mins_since_beneficiary_add", r"(?:added|saved).*(?:beneficiary|payee).*minutes|minutes.*(?:added|saved).*(?:beneficiary|payee)|beneficiary.*minutes|minutes.*beneficiary"),
    ("txn.amount_pct_of_monthly_avg", r"percent|%|per\s*cent"),
    ("account.balance", r"balance|could\s+still\s+spend|available\s+(?:to\s+spend|funds|money)|can\s+still\s+spend"),
    ("txn.hour", r"\bhour\b|o'clock|clock\s+in\s+dhaka"),
    ("event.customer.account_age_days", r"account\s+(?:was\s+)?opened|account\s+age|age\s+of\s+the\s+account|days\s+since\s+.*opened|account\s+is\s+\S+\s+days\s+old"),
    ("event.customer.last_active_days", r"last\s+active|inactive|days\s+since\s+.*active|been\s+active"),
    ("event.customer.avg_monthly_out", r"average\s+monthly|monthly\s+average"),
    ("event.customer.home_geo", r"usual\s+(?:city|district|place)|home\s+(?:city|district|area|geo)"),
    ("event.customer.age_band", r"age\s+band|\baged?\b"),
    ("event.customer.segment", r"segment"),
    ("event.counterparty.first_seen", r"first\s+(?:paid|seen)|first-seen"),
    ("event.counterparty.bank", r"payee'?s?\s+bank|bank\s+of\s+the\s+payee|payee\s+banks?\s+with|payee\s+is\s+at"),
    ("event.counterparty.name", r"payee'?s?\s+name|name\s+of\s+the\s+payee|payee\s+is\s+called"),
    ("event.counterparty.account_id", r"payee'?s?\s+account|account\s+of\s+the\s+payee|payee\s+account"),
    ("event.beneficiary.account_id", r"(?:beneficiary|saved\s+payee)'?s?\s+account"),
    ("event.beneficiary.bank", r"(?:beneficiary|saved\s+payee)'?s?\s+bank"),
    ("event.beneficiary.name", r"(?:beneficiary|saved\s+payee)'?s?\s+name"),
    ("event.merchant.category", r"merchant\s+(?:category|sells)|what\s+the\s+merchant\s+sells|merchant'?s?\s+category|category\s+of\s+the\s+merchant"),
    ("event.merchant.country", r"merchant'?s?\s+country|country\s+of\s+the\s+merchant|merchant\s+(?:is\s+)?(?:based|located)"),
    ("event.merchant.id", r"\bmerchant\b"),
    ("event.biller_category", r"bill(?:er)?\s+(?:category|type)|kind\s+of\s+bill|type\s+of\s+bill|bill\s+is\s+for"),
    ("event.source_country", r"remittance\s+came\s+from|came\s+from\s+.*country|source\s+country|country\s+.*remittance|remittance.*country"),
    ("event.source", r"paid\s+the\s+salary|salary\s+(?:came\s+from|source|payer|was\s+paid\s+by)|employer"),
    ("event.entry_mode", r"entry\s+mode|how\s+the\s+card\s+was\s+used"),
    ("event.rail", r"\brail\b"),
    ("event.memo", r"\bmemo\b|wrote|note\s+on"),
    ("event.agent_id", r"\bagent\b"),
    ("event.card_id", r"\bcard\b"),
    ("event.old_device_id", r"old\s+device|previous\s+device|device\s+before"),
    ("event.new_device_id", r"new\s+device|device\s+after"),
    ("event.device_id", r"\bdevice\b"),
    ("event.method", r"\bmethod\b|how\s+the\s+password\s+was\s+reset"),
    ("event.geo", r"\bplace\b|\bwhere\b|\blocation\b|\bcity\b|\bdistrict\b|\bgeo\b|made\s+from|made\s+in"),
    ("event.ref_seq", r"ref(?:erenced)?\s+seq|seq\s+of\s+the\s+earlier|which\s+event"),
    ("event.verdict", r"\bverdict\b"),
    ("event.type", r"event\s+type|type\s+of\s+(?:the\s+)?event|kind\s+of\s+event"),
    ("event.customer.id", r"customer\s+id|customer'?s?\s+id|the\s+customer\s+is\b"),
    ("event.account_id", r"account\s+id|account\s+number|own\s+account"),
    ("event.amount", r"\bamount\b|\btaka\b|\bsum\s+of\s+money\b"),
]


BOOL_FACTS = [
    ("counterparty.is_new", r"never\s+(?:been\s+)?paid|payee\s+is\s+new|new\s+payee|is\s+new\b"),
    ("counterparty.confirmed_fraud", r"confirmed.*fraud"),
    ("txn.geo_is_home", r"home\s+(?:city|district|area|geo|place)|usual\s+(?:city|district|place)"),
    ("event.success", r"log-?\s?in\s+(?:worked|succeeded|was\s+successful)|login\s+success|whether\s+the\s+log-?\s?in"),
]


def _fact(rest, full, op, value, filters):
    t = rest.lower()
    tf = full.lower()
    if isinstance(value, bool) or (op in ("eq", "neq") and re.search(r"\bwhether\b", t)):
        for name, pat in BOOL_FACTS:
            if re.search(pat, t):
                return name
    if re.search(r"percent|%|per\s*cent", tf) and re.search(r"average|monthly", tf):
        return "txn.amount_pct_of_monthly_avg"
    # features first when the text speaks of history (judged on the whole leaf text)
    if re.search(r"minutes?\s+before|(?:last|past)\s+\d+\s+minutes|minutes?\s+ago|minutes?\s+since|ago\b|\blatest\b|\bmost\s+recent\b|"
                 r"\bearlier\b|\bnumber\s+of\b|how\s+many|\btimes\b|\bsum\b|\btotal\b|\blargest\b|\bbiggest\b|\bhighest\b|"
                 r"\balready\b|\bdifferent\b|\bprevious\b|\blast\s+(?:memo|transfer|reset|device|password)", tf):
        if not re.search(r"first\s+paid|beneficiar|saved\s+(?:this|the)\s+payee|added\s+(?:this|the)\s+payee|days?\s+ago", tf):
            f = _feature(tf, op, value, filters)
            if f:
                return f
    for name, pat in EVENT_FIELD_PATTERNS:
        # facts whose meaning lives in the unit ("3 days ago", "30 minutes") are matched on the
        # whole leaf, because the comparator (with its unit) was cut out of `t`
        if re.search(pat, tf if name in UNIT_FACTS else t):
            if name == "event.customer.home_geo" and not isinstance(value, (str, list)) and op != "is_missing":
                continue
            if name == "event.amount" and re.search(r"percent|%", tf):
                continue
            return name
    # the operator part may hold the clue (e.g. "... is one of NPSB, RTGS" -> rail)
    if isinstance(value, str) and value in ("NPSB", "BEFTN", "RTGS", "INTERNAL") or \
            isinstance(value, list) and value and all(v in ("NPSB", "BEFTN", "RTGS", "INTERNAL") for v in value):
        return "event.rail"
    return None


# ---------------------------------------------------------------- entry point

def parse_condition(text):
    """Returns (condition, problems). problems lists parts linked to UNKNOWN facts."""
    ctx = Ctx()
    s = _prepare(text, ctx)
    errors = []
    items = _compact(_tokens(s), ctx, errors)
    tree = _tree(items)
    if tree is None:
        errors.append("no condition found")
        tree = {"fact": "UNKNOWN:empty", "op": "eq", "value": True}
    return tree, errors
