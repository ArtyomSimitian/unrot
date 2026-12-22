"""GitHub Actions annotations: `::error file=README.md,line=42::message`.

A workflow command is a whole line of a step's output that starts with
`::`. Everything README-controlled that goes into one (the file name, the
message, the block's output) is escaped, so it stays inside that one
command: a newline in it becomes %0A instead of starting a second command.
https://docs.github.com/actions/reference/workflow-commands-for-github-actions
"""

from __future__ import annotations

import re

# Other control characters (escape sequences) don't break a command, but
# they'd recolor the log, or reorder it (\u202a and on); tab stays.
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
# How Python holds a byte of a file name that isn't UTF-8; stdout can't encode it.
_SURROGATES = re.compile("[\ud800-\udfff]")


def escape_data(text: str) -> str:
    """The message part, after the second `::`."""
    text = _SURROGATES.sub("\ufffd", _CONTROLS.sub("", text))
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_property(text: str) -> str:
    """A `key=value` property: `:` and `,` would end the value early."""
    return escape_data(text).replace(":", "%3A").replace(",", "%2C")


MAX_MESSAGE = 4000  # characters; an image build log can be far longer


def shorten(message: str, limit: int = MAX_MESSAGE) -> str:
    """The start (what failed) and the end (why) of a long message."""
    if len(message) <= limit:
        return message
    if limit < 7:  # no room for a start, "\n...\n" and an end
        return message[:limit]
    head = limit // 4
    return f"{message[:head]}\n...\n{message[-(limit - head - 5):]}"


def command(kind: str, message: str, **properties: str | int) -> str:
    """One workflow command line, e.g. command("error", "boom", file="README.md", line=3)."""
    if kind not in ("error", "warning", "notice"):
        raise ValueError(f"not an annotation kind: {kind!r}")
    message = shorten(message)
    props = ",".join(f"{key}={escape_property(str(value))}" for key, value in properties.items())
    return f"::{kind}{' ' + props if props else ''}::{escape_data(message)}"
