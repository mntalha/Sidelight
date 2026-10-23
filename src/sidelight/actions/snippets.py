"""Which part of a reply's text goes into a box: a piece the model picked, taken from the text exactly as the text has
it, or the body of an HTTP request (a web page's JSON box wants the JSON, never the request line and its headers)."""

from __future__ import annotations

import re

_REQUEST_LINE = re.compile(r"^(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+\S+(?:\s+HTTP/\d(?:\.\d)?)?$")
_HEADER = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+:\s*\S.*$")
_CURL_DATA = re.compile(r"(?:^|\s)(?:-d|--data(?:-raw|-binary)?|--json)\s+'(.*?)'", re.S)


def part_of(part: str, text: str) -> str:
    """The piece of ``text`` that ``part`` is, exactly as ``text`` has it (``part`` may be spaced or indented
    differently); "" when ``part`` isn't in ``text``."""
    wanted = "".join(part.split())
    if not wanted:
        return ""
    kept = [(index, char) for index, char in enumerate(text) if not char.isspace()]
    start = "".join(char for _index, char in kept).find(wanted)
    if start < 0:
        return ""
    return text[kept[start][0] : kept[start + len(wanted) - 1][0] + 1]


def request_body(text: str) -> str:
    """The body of an HTTP request written out in full (request line, headers, blank line, body) or as a curl command
    (its ``-d '…'`` data); "" when ``text`` is neither, or has no body."""
    lines = text.strip().splitlines()
    if lines and lines[0].strip().startswith("curl "):
        data = _CURL_DATA.search(text)
        return data.group(1).strip() if data and data.group(1).strip()[:1] in ("{", "[") else ""
    if not lines or not _REQUEST_LINE.match(lines[0].strip()):
        return ""
    index = 1
    while index < len(lines) and lines[index].strip():
        if not _HEADER.match(lines[index].strip()):
            if lines[index].lstrip()[:1] in ("{", "[", "<"):
                break  # the body right after the headers, without the blank line
            return ""
        index += 1
    body = lines[index:]
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    return "\n".join(body)
