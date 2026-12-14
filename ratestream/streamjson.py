"""Stream the top-level object of a huge JSON file, one array element at a time.

json.load builds the whole document as Python objects, roughly 6x the file
size in memory. Event parsers (ijson and friends) avoid that but hand every
token back to Python, which is slow. This module sits in between: it walks
only the *top-level* object by hand (keys, colons, commas, brackets), and
gives each element of the arrays you name to json.JSONDecoder.raw_decode,
which parses it at C speed. Memory is bounded by the largest single element
plus the read buffer, not by the file.

Buffering: text is read in chunks into a string. When raw_decode fails
because the element runs past the end of the buffer, more text is read
(the chunk size doubles, so retries are amortised O(element size)) and the
decode is retried. Consumed text is dropped from the front of the buffer.

Telling "needs more data" from "malformed": a truncated element and a
malformed one both raise JSONDecodeError. If the same error comes back at
the same position after more data arrived *and* at least 64 characters
follow that position (longer than any literal such as "false"), the element
is malformed. An unterminated string can legitimately span reads, so it is
only called malformed at end of file or past `max_item` characters. Numbers
are the other trap: "1.5e" | "300" decodes as 1.5 and stops at the "e", so
a number ending within 64 characters of the buffer's end triggers a read.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, TextIO

_WS = " \t\n\r"
_MARGIN = 64  # longer than any JSON literal; see _value


class MalformedJSON(ValueError):
    def __init__(self, offset: int, msg: str):
        super().__init__(f"malformed JSON at character {offset:,}: {msg}")
        self.offset = offset
        self.msg = msg


class TopLevelReader:
    """Iterate a top-level JSON object.

    Yields ("value", key, value) for ordinary members, and for arrays named
    in `stream`: ("array", key) when the array starts (so an empty array is
    still visible), then ("item", key, index, value) for each element.
    """

    def __init__(self, f: TextIO, stream: set[str], chunk: int = 1 << 20, max_item: int = 256 << 20):
        self.f = f
        self.stream = stream
        self.chunk = chunk
        self.max_item = max_item
        self.buf = ""
        self.pos = 0
        self.base = 0  # file offset of buf[0]
        self.eof = False
        self.dec = json.JSONDecoder()

    # -- buffer management -------------------------------------------------
    def _more(self, want: int | None = None) -> bool:
        if self.eof:
            return False
        if self.pos > (1 << 20):  # drop consumed text
            self.base += self.pos
            self.buf = self.buf[self.pos :]
            self.pos = 0
        data = self.f.read(want or self.chunk)
        if not data:
            self.eof = True
            return False
        self.buf += data
        return True

    def _peek(self) -> str:
        while True:
            while self.pos < len(self.buf) and self.buf[self.pos] in _WS:
                self.pos += 1
            if self.pos < len(self.buf):
                return self.buf[self.pos]
            if not self._more():
                raise MalformedJSON(self.base + self.pos, "unexpected end of file")

    def _expect(self, ch: str) -> None:
        got = self._peek()
        if got != ch:
            raise MalformedJSON(self.base + self.pos, f"expected {ch!r}, found {got!r}")
        self.pos += 1

    def _value(self) -> Any:
        self._peek()
        want = self.chunk
        last_err = None
        while True:
            try:
                value, end = self.dec.raw_decode(self.buf, self.pos)
                # A number near the end of the buffer may continue in the next
                # read ("1.5e" | "300" decodes as 1.5 and stops at the "e").
                if (not self.eof and len(self.buf) - end < _MARGIN
                        and isinstance(value, (int, float)) and not isinstance(value, bool)):
                    raise json.JSONDecodeError("number may continue", self.buf, end)
                self.pos = end
                return value
            except json.JSONDecodeError as e:
                err = (e.pos, e.msg)
                # The same error at the same place, with plenty of text after
                # it, cannot be cured by reading more: the element is malformed.
                if (err == last_err and len(self.buf) - e.pos >= _MARGIN
                        and not e.msg.startswith(("Unterminated string", "number may continue"))):
                    raise MalformedJSON(self.base + e.pos, e.msg) from None
                if len(self.buf) - self.pos > self.max_item:
                    raise MalformedJSON(self.base + self.pos, f"element larger than {self.max_item:,} characters") from None
                last_err = err
                if not self._more(want):
                    if e.msg == "number may continue":
                        value, end = self.dec.raw_decode(self.buf, self.pos)  # at EOF the number is complete
                        self.pos = end
                        return value
                    raise MalformedJSON(self.base + e.pos, e.msg) from None
                want *= 2

    # -- the walk -----------------------------------------------------------
    def __iter__(self) -> Iterator[tuple]:
        self._expect("{")
        if self._peek() == "}":
            self.pos += 1
            return
        while True:
            if self._peek() != '"':
                raise MalformedJSON(self.base + self.pos, "expected a key")
            key = self._value()
            self._expect(":")
            if key in self.stream and self._peek() == "[":
                self.pos += 1
                yield ("array", key)
                i = 0
                if self._peek() == "]":
                    self.pos += 1
                else:
                    while True:
                        yield ("item", key, i, self._value())
                        i += 1
                        sep = self._peek()
                        self.pos += 1
                        if sep == "]":
                            break
                        if sep != ",":
                            raise MalformedJSON(self.base + self.pos - 1, f"expected ',' or ']' in {key}, found {sep!r}")
            else:
                yield ("value", key, self._value())
            sep = self._peek()
            self.pos += 1
            if sep == "}":
                break
            if sep != ",":
                raise MalformedJSON(self.base + self.pos - 1, f"expected ',' or '}}', found {sep!r}")
        # Only whitespace may follow.
        try:
            extra = self._peek()
        except MalformedJSON:
            return
        raise MalformedJSON(self.base + self.pos, f"unexpected {extra!r} after the top-level object")
