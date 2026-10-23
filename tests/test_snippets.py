"""Which part of a reply's text goes into a box: a piece the model picked, or the body of an HTTP request."""

import pytest

from sidelight.actions.snippets import part_of, request_body

BODY = """{
  "type": "Collection",
  "id": "my-new-collection",
  "stac_version": "1.0.0",
  "extent": {
    "spatial": { "bbox": [[-180, -90, 180, 90]] }
  },
  "links": []
}"""
REQUEST = f"""POST https://<your-geocatalog-endpoint>/stac/collections?api-version=2025-04-30-preview
Authorization: Bearer <token>
Content-Type: application/json

{BODY}
"""


def test_a_part_comes_out_exactly_as_the_text_has_it():
    reformatted = '{"type": "Collection", "id": "my-new-collection", "stac_version": "1.0.0", "extent": {"spatial": ' \
                  '{"bbox": [[-180,-90,180,90]]}}, "links": []}'
    assert part_of(reformatted, REQUEST) == BODY  # the model re-spaced it: what goes in is the block's own text
    assert part_of("Content-Type: application/json", REQUEST) == "Content-Type: application/json"
    assert part_of('{"id": "made-up"}', REQUEST) == ""  # not in the text: never pasted
    assert part_of("  \n", REQUEST) == ""


@pytest.mark.parametrize(
    "request_text",
    [
        REQUEST,
        REQUEST.replace("\n\n{", "\n{"),  # no blank line before the body
        REQUEST.replace("POST https", "POST  https").replace("preview\n", "preview HTTP/1.1\n"),
        REQUEST.replace("\n", "\r\n"),
        f"curl -X POST 'https://example.com/stac/collections' \\\n  -H 'Authorization: Bearer <token>' \\\n  -d '{BODY}'",
    ],
)
def test_an_http_request_or_curl_command_gives_its_body(request_text):
    assert request_body(request_text) == BODY


@pytest.mark.parametrize(
    "text",
    [
        BODY,  # already just the JSON
        "GET https://example.com/stac/collections\nAuthorization: Bearer <token>\n",  # no body
        "POST is how you create it.\n\n{}",  # prose, not a request line
        "POST https://example.com/x\nnot a header\n\n{}",
        "curl https://example.com/stac/collections",
        "Set the timeout to 30.",
    ],
)
def test_anything_else_has_no_body(text):
    assert request_body(text) == ""
