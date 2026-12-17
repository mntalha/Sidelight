"""A phone number split for a form that asks for its country code apart from the number: "+1 415 555 0100" is the
code "1" (picked from the form's list as "United States (+1)", say) and the number "4155550100"."""

from __future__ import annotations

import re

# The country calling codes (ITU-T E.164), by their digits: one-, two- and three-digit codes never begin alike.
_CODES = frozenset(
    "1 7 20 27 30 31 32 33 34 36 39 40 41 43 44 45 46 47 48 49 51 52 53 54 55 56 57 58 60 61 62 63 64 65 66 81 82 84 "
    "86 90 91 92 93 94 95 98 211 212 213 216 218 220 221 222 223 224 225 226 227 228 229 230 231 232 233 234 235 236 "
    "237 238 239 240 241 242 243 244 245 246 248 249 250 251 252 253 254 255 256 257 258 260 261 262 263 264 265 266 "
    "267 268 269 290 291 297 298 299 350 351 352 353 354 355 356 357 358 359 370 371 372 373 374 375 376 377 378 379 "
    "380 381 382 383 385 386 387 389 420 421 423 500 501 502 503 504 505 506 507 508 509 590 591 592 593 594 595 596 "
    "597 598 599 670 672 673 674 675 676 677 678 679 680 681 682 683 685 686 687 688 689 690 691 692 850 852 853 855 "
    "856 880 886 960 961 962 963 964 965 966 967 968 970 971 972 973 974 975 976 977 992 993 994 995 996 998".split()
)


def split_phone(phone: str) -> tuple[str, str]:
    """``phone`` as its country code and national number, digits only ("+44 20 7946 0958": ("44", "2079460958")); the
    code is "" when the number doesn't start with one (+ or 00)."""
    text = phone.strip()
    digits = re.sub(r"\D", "", text)
    international = text.startswith("+") or text.startswith("00")
    if text.startswith("00"):
        digits = digits[2:]
    if not international:
        return "", digits
    for length in (1, 2, 3):
        if digits[:length] in _CODES:
            national = digits[length:]
            if "(0)" in text and national.startswith("0"):
                national = national[1:]  # "+44 (0)20 …": the 0 isn't dialled after the code
            return digits[:length], national
    return "", digits


def code_option(code: str, options: list[str], country: str = "") -> str | None:
    """The choice that stands for the calling code ``code`` ("United States (+1)", "+1", "US +1"); of several with
    that code (the United States and Canada share +1), the one that names ``country``."""
    if not code:
        return None
    pattern = re.compile(rf"(^|[^\d+])\+{re.escape(code)}(?!\d)|^\(?{re.escape(code)}\)?$")
    matching = [option for option in options if pattern.search(option.strip())]
    if len(matching) <= 1:
        return matching[0] if matching else None
    if country.strip():
        from sidelight.apply.mapping import choose_option

        named = choose_option(country, matching)
        if named is not None:
            return named
    return None
