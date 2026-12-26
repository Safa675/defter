"""Name comparison for matching: contact tags, typos and missing middle names. Suggestions only, never an auto-merge.

"Ayşe Kaya İTÜ" is Ayşe Kaya with a note to self, so a trailing 1-3 letter upper-case tag is taken off before comparing.
Two different tags on one name ("Eda İTÜ", "Eda ODT") say these are two people.
"""

from __future__ import annotations

TAG_CLASH_PENALTY = 0.2


def split_tag(name: str) -> tuple[str, str | None]:
    """'Ayşe Kaya İTÜ' → ('Ayşe Kaya', 'İTÜ'). A lone initial ('Aslı K') is a surname, not a tag."""
    words = name.split()
    if len(words) < 2:
        return name, None
    last, rest = words[-1], words[:-1]
    if not (last.isalpha() and len(last) <= 3 and last.isupper()):
        return name, None
    if not any(c.islower() for w in rest for c in w):  # "ALİ CAN": everything is upper case
        return name, None
    if len(last) == 1 and len(rest) < 2:
        return name, None
    return " ".join(rest), last


def tag_clash(a: str, b: str) -> bool:
    ta, tb = split_tag(a)[1], split_tag(b)[1]
    return bool(ta and tb and ta != tb)


def jaro_winkler(a: str, b: str) -> float:
    if a == b:
        return 1.0 if a else 0.0
    if not a or not b:
        return 0.0
    reach = max(max(len(a), len(b)) // 2 - 1, 0)
    used, hits = [False] * len(b), []
    for i, ch in enumerate(a):
        for j in range(max(0, i - reach), min(len(b), i + reach + 1)):
            if not used[j] and b[j] == ch:
                used[j] = True
                hits.append(ch)
                break
    if not hits:
        return 0.0
    other = [b[j] for j in range(len(b)) if used[j]]
    swaps = sum(x != y for x, y in zip(hits, other)) / 2
    m = len(hits)
    jaro = (m / len(a) + m / len(b) + (m - swaps) / m) / 3
    prefix = 0
    for x, y in zip(a[:4], b[:4]):
        if x != y:
            break
        prefix += 1
    return jaro + prefix * 0.1 * (1 - jaro)


def token_set(a: list[str], b: list[str]) -> float:
    """Share of the shorter name's words that the longer one has: 1.0 for 'ayse kaya' in 'ayse nur kaya'."""
    sa, sb = set(a), set(b)
    return len(sa & sb) / min(len(sa), len(sb)) if sa and sb else 0.0


def similar(a: list[str], b: list[str]) -> tuple[str, float] | None:
    """('name_partial' | 'name_fuzzy', confidence) for two names of at least two words, else None.

    A typo may sit in one word of five or more letters; shorter surnames one letter apart (Kaya, Kara) are other people.
    """
    if min(len(a), len(b)) < 2 or any(len(w) < 2 for w in (*a, *b)):
        return None
    if a != b and token_set(a, b) == 1.0:
        return "name_partial", 0.62
    if len(a) != len(b):
        return None
    off = [(x, y) for x, y in zip(a, b) if x != y]
    if len(off) == 1 and min(map(len, off[0])) >= 5:
        score = jaro_winkler(*off[0])
        if score >= 0.92:
            return "name_fuzzy", round(0.45 + (score - 0.92) * 1.25, 2)
    return None
