"""ASCII emoticons on the air, graphic icons on the screen.

What is sent and stored is always the plain ASCII text; the web page draws a small icon in place of an emoticon when it shows a message.
The list and the matching rule mirror the pager project's src/emoticons.h (radiohound/pager-tracker).

An emoticon is the longest entry of EMOTICONS found at a position, preceded by the start of the text or whitespace and followed by the
end, whitespace or one of  . , ! ?   So "10:30", "http://x", "(c)", "re:)", "3:1" and ":))" are not turned into faces.
"""

# (ascii, name): the name is what the page maps to an icon
EMOTICONS = [
    (":)", "smile"), (":-)", "smile"),
    (":(", "sad"), (":-(", "sad"),
    (";)", "wink"), (";-)", "wink"),
    (":D", "grin"), (":-D", "grin"),
    ("XD", "laughing"),
    (":P", "tongue"), (":-P", "tongue"),
    (":O", "surprised"), (":-O", "surprised"),
    (":|", "neutral"), (":-|", "neutral"),
    (":/", "unsure"), (":-/", "unsure"),
    (":'(", "crying"), ("T_T", "crying hard"),
    (":*", "kiss"),
    ("<3", "heart"), ("</3", "broken heart"),
    ("(y)", "thumbs up"), ("(n)", "thumbs down"),
    ("o/", "wave"), ("\\o/", "cheer"),
    ("B)", "cool"), ("8-)", "cool"),
    ("O:)", "angel"), (">:(", "angry"),
    ("-_-", "unimpressed"), ("^_^", "happy"),
    (":3", "cute"),
]
_AFTER_OK = ".,!?"


def match(text, pos):
    """(name, length) of the emoticon starting at text[pos], or None."""
    if pos > 0 and not text[pos - 1].isspace():
        return None
    best = None
    for ascii_, name in EMOTICONS:
        n = len(ascii_)
        if best is not None and n <= best[1]:
            continue
        if not text.startswith(ascii_, pos):
            continue
        end = pos + n
        if end < len(text) and not text[end].isspace() and text[end] not in _AFTER_OK:
            continue
        best = (name, n)
    return best


def split(text):
    """The text as a list of parts: {"t": "plain text"} and {"e": "smile", "a": ":)"} (the emoticon and the ASCII it stands for)."""
    parts, buf, i = [], [], 0
    while i < len(text):
        got = match(text, i)
        if got:
            if buf:
                parts.append({"t": "".join(buf)})
                buf = []
            parts.append({"e": got[0], "a": text[i:i + got[1]]})
            i += got[1]
        else:
            buf.append(text[i])
            i += 1
    if buf:
        parts.append({"t": "".join(buf)})
    return parts
