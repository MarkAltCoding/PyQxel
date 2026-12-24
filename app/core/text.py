"""Writing that code assembles, so it reads as the rest of PyQxel's text does."""

import re
from collections.abc import Sequence


def listed(items: Sequence[str], conjunction: str = "and") -> str:
    """``items`` as an English list, with the serial comma from three items on, as in
    "A, B, and C"; two items are joined by the conjunction alone."""
    if len(items) < 3:
        return f" {conjunction} ".join(items)
    return f"{', '.join(items[:-1])}, {conjunction} {items[-1]}"


def with_article(phrase: str) -> str:
    """``phrase`` after "a" or "an", by its first letter, as in "an EODHD or FMP key". Right
    for the providers' names, all of which are said as they are spelled."""
    return f"{'an' if phrase[:1].upper() in 'AEIOU' else 'a'} {phrase}"


def inert(text: str, *tags: str) -> str:
    """``text`` made unable to close any of ``tags`` when it is placed inside them: each
    closing tag's ``</`` becomes ``&lt;/``, in any case and with any space before the
    name, so a page quoting ``</article>`` cannot blur where one article ends."""
    names = "|".join(re.escape(tag) for tag in tags)
    return re.sub(rf"</(?=\s*(?:{names})\b)", "&lt;/", text, flags=re.IGNORECASE)


SMALL_WORDS: frozenset[str] = frozenset(
    {"a", "an", "and", "at", "for", "in", "of", "on", "or", "the", "to"}
)
"""Words left in lower case inside a tidied name, as "Bank of America"."""

KEPT_UPPER: frozenset[str] = frozenset(
    {
        "ADR",
        "ADS",
        "AG",
        "AI",
        "AS",
        "ASA",
        "BV",
        "ESG",
        "ETF",
        "ETFS",
        "ETN",
        "ETP",
        "II",
        "III",
        "IV",
        "IX",
        "MSCI",
        "NA",
        "NV",
        "OYJ",
        "REIT",
        "SA",
        "SAB",
        "SE",
        "SPA",
        "UK",
        "US",
        "USA",
        "VI",
        "VII",
        "VIII",
        "XI",
        "XII",
        "IBM",
        "ING",
        "AXA",
        "UBS",
        "USD",
        "CEO",
        "ESG",
        "AMC",
        "AMD",
        "BYD",
        "NYSE",
        "EUR",
        "JPY",
        "TIPS",
        "ACWI",
        "EAFE",
    }
)
"""Words kept in capitals: acronyms, company forms abroad, and Roman numerals. A word
with no vowel (PLC, HSBC, SPDR) or with a digit or ampersand (3M, S&P) is kept too."""


SPELLED: dict[str, str] = {
    "ISHARES": "iShares",
    "IONQ": "IonQ",
    "JPMORGAN": "JPMorgan",
    "NVIDIA": "NVIDIA",
    "PAYPAL": "PayPal",
    "BLACKROCK": "BlackRock",
    "LTD": "Ltd",
    "INTL": "Intl",
    "HLDGS": "Hldgs",
    "HLDG": "Hldg",
    "GRP": "Grp",
    "MFG": "Mfg",
    "SVCS": "Svcs",
    "PPTYS": "Pptys",
}
"""Words written as the company writes them, or abbreviations with no vowel that are
not acronyms."""

SHORT_WORDS: frozenset[str] = frozenset(
    {
        "INC",
        "CO",
        "COM",
        "OIL",
        "GAS",
        "BIO",
        "ONE",
        "TWO",
        "NEW",
        "CAR",
        "AIR",
        "SKY",
        "BAY",
        "BIG",
        "TOP",
        "SUN",
        "FOX",
        "ART",
        "LAB",
        "NET",
        "WEB",
        "AGE",
        "ACE",
        "ALL",
        "BOX",
        "CAP",
        "DAY",
        "EYE",
        "FIT",
        "FUN",
        "HUB",
        "KEY",
        "MAX",
        "PAY",
        "PET",
        "RED",
        "SEA",
        "TEA",
        "TOY",
        "WAY",
        "ZOO",
        "ICE",
        "GOLD",
        "BAR",
        "BEE",
        "OAK",
        "DIG",
    }
)
"""Words of three letters or fewer that are words, not acronyms (AES, EOG, CSX)."""

STATE_TAG: re.Pattern[str] = re.compile(r"\s*/[A-Z]{2,3}/?\s*$")
"""The state of incorporation the SEC appends to some names, as in "BANK OF AMERICA CORP
/DE/"."""


SPLIT_DOT_COM: re.Pattern[str] = re.compile(r"(?<=[A-Za-z]) Com(?= Inc\b| Corp\b|,|$)")
"""A web address split in two in a name already in normal case ("Amazon Com Inc")."""


def _tidy_part(part: str, first: bool) -> str:
    """One letters-only part of a name in capitals, in normal case."""
    if part in SPELLED:
        return SPELLED[part]
    if len(part) == 1:
        return part
    lower = part.lower()
    if lower in SMALL_WORDS:
        return lower.capitalize() if first else lower
    if (
        part in KEPT_UPPER
        or (len(part) <= 3 and part not in SHORT_WORDS)
        or not any(letter in "AEIOUY" for letter in part)
    ):
        return part
    if lower.startswith("mc") and len(lower) > 3:
        return "Mc" + lower[2:].capitalize()
    return lower.capitalize()


def tidy_name(name: str) -> str:
    """A company's or fund's name written in capitals, as the SEC and some providers give
    them ("MICROSOFT CORP"), in normal case ("Microsoft Corp"), keeping acronyms such as
    "S&P", "PLC", and "ETF". A name with any lower-case letter is left as it is."""
    if not name:
        return name
    if any(character.islower() for character in name):
        return SPLIT_DOT_COM.sub(".com", name)
    name = STATE_TAG.sub("", name)
    words = []
    for index, word in enumerate(name.split(" ")):
        if any(character.isdigit() or character == "&" for character in word):
            words.append(word)
            continue
        # A web address the SEC splits in two ("AMAZON COM INC") is joined again.
        if word == "COM" and words and words[-1].isalpha():
            words[-1] += ".com"
            continue
        words.append(
            re.sub(
                r"[A-Z']+",
                lambda match: _tidy_part(match.group(0), index == 0 and match.start() == 0),
                word,
            )
        )
    return " ".join(words)


_GLUED_TAKEAWAYS = re.compile(r"^\s*key takeaways\s*:?\s*", re.IGNORECASE)
_SPLIT_AMOUNT = re.compile(r"(\$\d[\d,]*)\. (\d)")
_CUT_AT_ABBREVIATION = re.compile(
    # A month, title, or "vs." never ends a sentence, nor, almost ever, a number of one
    # to three digits ("about 13."); a year (four digits) or "Inc." may.
    r"\b(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec|Mr|Ms|Dr|vs|\d{1,3})\.$"
)


def tidy_summary(text: str) -> str:
    """A publisher's news summary as a reader should see it: without a "Key Takeaways"
    label glued to its first words, with dollar amounts a feed split in two ("$205. 26
    billion") joined again, and, when the feed cut it off at an abbreviation or inside a
    number ("at the Dec.", "about 13."), ended with an ellipsis rather than a false full
    stop."""
    text = _GLUED_TAKEAWAYS.sub("", text)
    text = _SPLIT_AMOUNT.sub(r"\1.\2", text)
    if _CUT_AT_ABBREVIATION.search(text):
        text = text[:-1] + "…"
    return text
