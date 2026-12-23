"""Compare reviewed ERPNext rich text with what WooCommerce stored.

WooCommerce's REST API always filters descriptions through ``wp_filter_post_kses``. ERPNext's
Text Editor stores editor-only markup that this removes (``contenteditable`` on the marker
``<span class="ql-ui">`` of every list item) and inline styles that it drops (any value with
parentheses, such as ``color: rgb(0, 0, 0)``). The stored text then never equals the ERPNext text
byte for byte, although nothing a customer reads was lost.

``compare_html`` reports how two descriptions differ:

* ``identical``      the same text;
* ``serialization``  the same words, structure, links and images; only markup that carries no
                     content differs (entities, whitespace, editor attributes, styles);
* ``content``        words, structure, a link or an image differ. ``detail`` says what.
"""
from html.parser import HTMLParser
import re

VOID = {"br", "img", "hr", "input", "source", "wbr", "col", "area", "embed", "track"}
BLOCK = {"p", "div", "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tfoot",
         "tr", "td", "th", "blockquote", "pre", "hr", "br", "section", "article", "figure", "figcaption", "dl", "dt", "dd"}
# Attributes that carry content. Everything else is presentation or editor state.
CONTENT_ATTRIBUTES = {"href", "src", "alt", "title", "data-list", "colspan", "rowspan", "start", "id", "name", "value",
                      "datetime", "cite", "controls", "poster"}
ALIASES = {"b": "strong", "i": "em", "strike": "s", "del": "s"}
_SPACE = re.compile(r"[\s\u00a0]+")


class _Canonical(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tokens, self.open = [], []

    def _emit(self, token):
        self.tokens.append(token)

    def handle_starttag(self, tag, attrs):
        tag = ALIASES.get(tag, tag)
        kept = tuple(sorted((k, _SPACE.sub(" ", v or "").strip()) for k, v in attrs if k in CONTENT_ATTRIBUTES))
        # A wrapper without content attributes is presentation: its text and children still count.
        plain = tag in ("div", "span", "font") and not kept
        if tag not in VOID:
            self.open.append((tag, plain))
        if plain:
            if tag == "div":
                self._emit(("break",))
            return
        self._emit(("tag", tag, kept))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if ALIASES.get(tag, tag) not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = ALIASES.get(tag, tag)
        if tag in VOID or tag not in [t for t, _ in self.open]:
            return
        while self.open:
            name, plain = self.open.pop()
            if not plain:
                self._emit(("end", name))
            elif name == "div":
                self._emit(("break",))
            if name == tag:
                break

    def handle_data(self, data):
        self._emit(("text", data))

    def finish(self):
        self.close()
        while self.open:
            name, plain = self.open.pop()
            self._emit(("end", name) if not plain else ("break",))
        return self.tokens


def canonical(html):
    """Comparable token list: words, structure, links and images."""
    parser = _Canonical()
    parser.feed(str(html or ""))
    raw, merged = parser.finish(), []
    for token in raw:
        if token[0] == "text" and merged and merged[-1][0] == "text":
            merged[-1] = ("text", merged[-1][1] + token[1])
        else:
            merged.append(token)

    def edge(token):
        return token is None or token[0] == "break" or (token[0] in ("tag", "end") and token[1] in BLOCK)

    # White space is collapsed, and does not count at the edge of a block.
    tokens = []
    for index, token in enumerate(merged):
        if token[0] != "text":
            if token[0] != "break":
                tokens.append(token)
            elif tokens and tokens[-1] != ("break",):
                tokens.append(token)
            continue
        text = _SPACE.sub(" ", token[1])
        if edge(merged[index - 1] if index else None):
            text = text.lstrip()
        if edge(merged[index + 1] if index + 1 < len(merged) else None):
            text = text.rstrip()
        if text:
            tokens.append(("text", text))
    # A div boundary matters only between two runs of text ("a</div><div>b" is not "ab").
    kept = [t for i, t in enumerate(tokens) if t != ("break",) or (
        0 < i < len(tokens) - 1 and not edge(tokens[i - 1]) and not edge(tokens[i + 1]))]
    return kept


def _describe(token):
    if token is None:
        return "nothing"
    if token[0] == "text":
        text = token[1]
        return f'the text "{text[:60]}{"…" if len(text) > 60 else ""}"'
    if token[0] == "tag":
        return f"<{token[1]}{''.join(f' {k}={v[:60]}' for k, v in token[2])}>"
    return f"</{token[1]}>" if token[0] == "end" else "a line break"


def compare_html(expected, observed):
    """Return ``(kind, detail)`` for the reviewed text and the stored text."""
    expected, observed = str(expected or "").strip(), str(observed or "").strip()
    if expected == observed:
        return "identical", ""
    want, have = canonical(expected), canonical(observed)
    if want == have:
        return "serialization", "WordPress changed only markup that carries no content"
    for index in range(max(len(want), len(have))):
        a = want[index] if index < len(want) else None
        b = have[index] if index < len(have) else None
        if a != b:
            if a and b and a[0] == b[0] == "text":  # show where the words part
                start = next((i for i, (x, y) in enumerate(zip(a[1], b[1])) if x != y), min(len(a[1]), len(b[1])))
                start = max(0, start - 20)
                a, b = ("text", a[1][start:]), ("text", b[1][start:])
            return "content", f"ERPNext has {_describe(a)}, WooCommerce has {_describe(b)}"
    return "content", ""


class _Presentation(HTMLParser):
    """Presentation markup, without what WordPress is known to remove."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.seen = []

    def handle_starttag(self, tag, attrs):
        kept = []
        for name, value in attrs:
            value = _SPACE.sub(" ", value or "").strip()
            if name == "contenteditable" or name == "spellcheck" or name.startswith("on"):
                continue
            if name == "style":
                rules = [":".join(part.strip() for part in rule.split(":", 1)) for rule in value.split(";") if rule.strip()]
                value = ";".join(rule for rule in rules if "(" not in rule)
                if not value:
                    continue
            kept.append((name, value))
        if kept:
            self.seen.append((tag, tuple(sorted(kept))))


def presentation_differs(expected, observed):
    """Would writing ``expected`` again change more than what WordPress removes anyway?"""
    parsers = []
    for html in (expected, observed):
        parser = _Presentation()
        parser.feed(str(html or ""))
        parser.close()
        parsers.append(parser.seen)
    return parsers[0] != parsers[1]
