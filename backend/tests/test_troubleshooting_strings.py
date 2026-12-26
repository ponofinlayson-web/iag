"""Every user-visible string docs/TROUBLESHOOTING.md quotes must still be in the tree.

The protocol line (SKILL.md, rows 46/48): a fix that changes what a user sees adds its entry to
TROUBLESHOOTING.md in the same PR, and a docs test fails the build when a quoted string leaves the
tree. This is that test. A support bot retrieves these strings; a stale one is worse than none.

Contract: every ```text block under an entry's **What you see** (the region before **Cause**) makes
one claim per line - the tree contains that text. Empty lines and lines starting with '#' are
ignored. The search space is the tracked source tree minus documents (*.md, docs-site/ - the
generated mdx quotes the guide verbatim and would self-match -, SPECS/) and minus tests (a test
asserts what the product says: a second copy of the string, not the string). The file list comes
from `git ls-files` when git answers and the tree is a checkout; otherwise from a walk with the
same exclusions - never a skip, because a skip would silence the check exactly where rotted
strings go unnoticed.

How a line is pinned (when this was written, 12 of the 26 lines were not literal substrings of
the code). Each source file is reduced to a "string view": its string
expressions in source order, each interpolation a HOLE, two expressions separated by a marker.
  .py      Python's own tokenizer: STRING tokens (quotes, prefixes and escapes decoded); an
           f-string's literal pieces with each {expression} a hole (3.12 tokenises f-strings as
           FSTRING_*, PEP 701); adjacent literals joined - implicit concatenation.
  .ts/.tsx only user text, one expression each: a template literal's text (each ${...} a hole), a
           string literal's text, a run of JSX text between tags (each {...} a hole). Identifiers and
           comments are dropped, so a line cannot pin through a comment that says the same words.
Both sides are split into words the same way (on anything that is not a word character), so
punctuation never has to be matched. The doc line carries a PLACEHOLDER wherever it says a value
goes (<placeholder>, ..., ...). The line pins when its words can be read off ONE string expression
of one file, in order:
  - a word must match a word exactly (no hole inside a word);
  - a view HOLE may absorb a run of doc words only when that run is a WHOLE string of the same
    file - one expression without a hole, exactly: `{ENV_KEY} is required` stands for the doc's
    `IAG_CONNECTOR_KEY is required` because "IAG_CONNECTOR_KEY" is a string in that file;
    `{attribute} already exists` stands for `userName already exists` because "userName" is a dict
    key there. A fragment does not: a sibling message reworded but keeping its first words must
    fail its own line (found in review, 2026-12-25); a renamed constant fails; a docstring is not
    a string.
  - a doc PLACEHOLDER absorbs a short run of view tokens up to the next doc word, or - when the
    rest of the expression is holes - the remaining doc words as one literal of the file (a
    constant inlined by name: {GENERATE_HINT}).
A line quoting a JSON response body makes one claim per quoted token, each pinned by that same
rule on its own: the serializer assembles the body from expressions in more than one file (the
envelope keys are dict keys in core/scim.py, the detail text is raised in routers/scim.py), and a
rotted detail must fail the body even when its words survive elsewhere (found in review, 2026-12-25:
a bag of words passed exactly that). A token that is a pure placeholder (`"<error type>"`) or a pure number (the
status code) describes a value and is not a claim. A leading `SomeError: ` is the traceback's
label, not the string's, and is not pinned.
A block no rule can pin - framework output, a rendered example - carries `<!-- unpinnable: <reason>
-->` on its opening fence; the test requires the reason and lists every marked block, so the list
stays short and visible. One block is marked today: the 422 envelope, which is FastAPI's
RequestValidationError body (its keys pin only by accident - `detail` through ci.yml).
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import tokenize

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DOC = os.path.join(ROOT, "docs", "TROUBLESHOOTING.md")
EXCLUDED_DIRS = ("docs", "docs-site", "SPECS", "node_modules", ".git", "__pycache__", "static", "dist")
EXCLUDED_SUFFIXES = (".md", ".mdx", ".pyc", ".lock", ".png", ".jpg", ".svg", ".ico", ".woff", ".woff2")
HOLE = "\x00"
PLACEHOLDER = "\x01"
MAX_PLACEHOLDER_SKIP = 60  # view tokens a doc placeholder may absorb: a value, not a paragraph


# --- the tree -------------------------------------------------------------------------------------

def source_files() -> list[str]:
    """Tracked source files, repo-relative, minus documents and minus tests. A test asserts what the
    product says - it is a second copy of the string, not the string: with tests in the search
    space a rotted product string still pins through its own assertion (seen: deps.py's "Password
    change required" survived a rename because test_must_change_password_enforcement.py quotes it).
    git ls-files when it works, else a walk with the same exclusions."""
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        out = None
    if out is not None and out.returncode == 0 and out.stdout.strip():
        names = out.stdout.split("\n")
    else:
        names = []
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIRS and d != "tests"]
            names.extend(os.path.relpath(os.path.join(dirpath, f), ROOT).replace("\\", "/") for f in filenames)
    keep = []
    for n in names:
        n = n.strip().replace("\\", "/")
        if not n or n.startswith((".git/", "node_modules/")):
            continue
        parts = n.split("/")
        if parts[0] in EXCLUDED_DIRS or "tests" in parts[:-1] or n.endswith(EXCLUDED_SUFFIXES):
            continue
        keep.append(n)
    return sorted(keep)


# --- string views ---------------------------------------------------------------------------------

def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _unquote(literal: str) -> str:
    """A STRING token's content as the runtime sees it: prefix and matching quotes off (a triple
    quote too), then the escape sequences decoded - a source `\\"` is a `"` to the user."""
    body = re.sub(r"^[rRbBuUfF]{0,2}", "", literal)
    for q in ('"""', "'''", '"', "'"):
        if body.startswith(q) and body.endswith(q) and len(body) >= 2 * len(q):
            body = body[len(q):-len(q)]
            break
    return body.replace('\\"', '"').replace("\\'", "'").replace("\\\\", "\\").replace("\\n", " ").replace("\\t", " ")


EXPR = "\x02"  # separates two string expressions in a view (see _py_string_view)


def _py_string_view(text: str) -> str:
    """Every string a Python file contains, in source order, as the runtime would see it: STRING
    tokens' contents; an f-string's literal pieces with each {expression} a HOLE; adjacent literals
    joined - implicit concatenation. A constant inlined into an f-string ({ENV_KEY}) is a hole like
    any interpolation: text that comes from elsewhere. Two string expressions are separated by
    EXPR: between implicitly concatenated literals the tokenizer yields nothing else, between
    separate expressions it yields at least a newline, an operator or a keyword."""
    pieces: list[str] = []
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return norm(text)
    start, end, middle = (getattr(tokenize, n, -k) for k, n in enumerate(("FSTRING_START", "FSTRING_END", "FSTRING_MIDDLE"), 1))
    skip = {tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT, tokenize.COMMENT,
            tokenize.ENCODING, tokenize.ENDMARKER}
    # a docstring is a bare STRING statement: not user text, and not a constant's value either - so
    # a hole must not absorb doc words through a docstring that mentions a name (found in review,
    # 2026-12-25)
    layout = {tokenize.NL, tokenize.COMMENT, tokenize.ENCODING}

    def is_docstring(i: int) -> bool:
        prev = next((toks[k].type for k in range(i - 1, -1, -1) if toks[k].type not in layout), None)
        nxt = next((toks[k].type for k in range(i + 1, len(toks)) if toks[k].type not in layout), None)
        return (prev in (None, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)
                and nxt in (None, tokenize.NEWLINE, tokenize.ENDMARKER))
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.type == tokenize.STRING:
            if not is_docstring(i):
                pieces.append(_unquote(t.string))
            i += 1
        elif t.type == start:
            i += 1
            while i < len(toks) and toks[i].type != end:
                if toks[i].type == middle:
                    pieces.append(toks[i].string)
                elif toks[i].type == start:  # a nested f-string: a hole
                    depth = 1
                    pieces.append(HOLE)
                    while i < len(toks) and depth:
                        i += 1
                        depth += toks[i].type == start
                        depth -= toks[i].type == end
                    continue
                else:
                    pieces.append(HOLE)  # an {expression}: a hole between the literal pieces
                i += 1
            i += 1
        else:
            if t.type not in skip and pieces and not pieces[-1].endswith(EXPR):
                pieces.append(EXPR)  # something that is not part of the string: an expression ends
            i += 1
    joined = " ".join(pieces)
    for _ in range(3):
        joined = joined.replace(HOLE + " ", HOLE).replace(" " + HOLE, HOLE)
        joined = joined.replace(" " + EXPR + " ", EXPR).replace(EXPR + " ", EXPR).replace(" " + EXPR, EXPR)
    # the holes and markers are structure: norm() must not eat them, so collapse runs of spaces only
    return re.sub(r" {2,}", " ", joined).strip()


def _strip_block_comments(text: str) -> str:
    """/* ... */ removed, outside string literals (template pieces are blank already). A `<Tag>` in
    a doc comment would otherwise open an element in the walk below."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'":
            j = i + 1
            while j < n and text[j] != ch:
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:min(j, n) + 1])
            i = j + 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            out.append(" ")
            i = n if end == -1 else end + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _text_outside_braces(seg: str, brace: int) -> tuple[str, int]:
    """The text of a JSX segment outside {...} expression containers, each container one hole, and
    the {...} depth at the segment's end (a container may open on one line and close on a later one:
    `{rows.map((r) => (\\n <tr>...` - its code is not text, on any of those lines)."""
    out, i, n = [], 0, len(seg)
    while i < n:
        ch = seg[i]
        if ch == "{":
            if brace == 0:
                out.append(" " + HOLE + " ")
            brace += 1
        elif ch == "}":
            brace = max(0, brace - 1)
        elif brace == 0:
            out.append(ch)
        i += 1
    return "".join(out).strip(), brace


def _ts_string_view(text: str) -> str:
    """Only the text a .ts/.tsx file shows a user, one expression each: a template literal's text
    (each ${...} a hole; may span lines), a string literal's text, or a run of JSX text between
    tags (each {...} a hole; may span lines). A string literal counts wherever it sits, a JSX
    attribute included - `title="Reminder outbox"` is a message. Identifiers and comments are
    dropped - a doc line must not pin through a comment that happens to say the same words.
    A tag is found with a small line scanner, not a parser: an opening `<` is a tag only when it
    does not follow a word character, `)`, `]`, `.`, `,` or a quote (a generic: `request<T>(`, a
    comparison: `a < b`), a closing `</` always is, a fragment `<>` / `</>` is one too; the tag's `>`
    is the first one outside a
    {...} attribute - `onClick={() => x}` has a `>` that is not the tag's end - and a tag whose
    attributes span lines closes on a later line (self-closing included). Comments are dropped
    first, outside literals: a `<Modal>` in a doc comment would open an element. A {...} expression
    container may span lines too; its code is not text on any of them, while an element nested in
    it has its own text (`{rows.map((r) => (<tr><td>Cell</td></tr>))}`); the count is per open element
    and a tag never reads it (a tag's own braces start at 0), so it survives a tag that spans lines.
    A `//` is a comment outside
    an element only, to the end of the line whatever it holds: inside an element it is text
    (`<p>See the //edge case</p>`). A `{` or `}` inside a regex literal in a container is counted
    as a brace (rare; regexes live at module level).
    One shape is not seen, and it fails loud (a quoted line is reported missing, never wrongly
    pinned on words that are not its own): a comparison written with spaces (`a < b && c > d`)
    reads as a tag from `< b` to `c >`, and the block's code reads as JSX text. Not in the tree
    on 2026-12-26; the test `test_a_comparison_is_not_a_tag` names it."""
    out: list[str] = []
    # template literals first, from the whole text: they may span lines (DOTALL), and an escaped
    # backtick inside one is content, not its end
    for m in re.finditer(r"`((?:[^`\\]|\\.)*)`", text, re.S):
        out.append(re.sub(r"\$\{[^{}]*\}", HOLE, m.group(1)))
    text = re.sub(r"`(?:[^`\\]|\\.)*`", " ", text, flags=re.S)
    # a string literal: its quotes are a PAIR - "..." or '...' with escapes honoured, so
    # 'it is "quoted" here' is one literal and a fragment of it is not - and they do not sit
    # inside a word: an apostrophe in "don't" / "it's" is text
    STR = r"""(?<![\w`])"((?:[^"\n\\]|\\.)*)"(?![\w`])|(?<![\w`])'((?:[^'\n\\]|\\.)*)'(?![\w`])"""
    # block comments go before the walk, outside string literals: a `<Modal>` in a doc comment would
    # open an element and the code after it would read as text. (Line comments go per line below,
    # after the line's literals are blanked, so a `//` inside a literal is content.)
    text = _strip_block_comments(text)
    NOT_BEFORE = ")].,'\""  # a `<` right after one of these is a generic or a comparison, not a tag

    def tag_open(ln: str, i: int):
        """(name match, depth delta) when ln[i] is a `<` that opens or closes a JSX tag, else None.
        A closing `</` is always a tag (`first text</p>` closes right after a word); an opening `<`
        is one only when it does not follow a word character, `)`, `]`, `.`, `,` or a quote - a
        generic (`request<T>(`) or a comparison (`a < b`). A fragment `<>` / `</>` is a tag too (the
        same guard for `<>`; `<>` is never a generic): text directly inside one is text."""
        if ln[i] != "<":
            return None
        m = re.match(r"<(/?)>", ln[i:]) or re.match(r"<(/?)([A-Za-z][\w.]*)", ln[i:])
        if not m:
            return None
        if not m.group(1) and i and (ln[i - 1].isalnum() or ln[i - 1] in NOT_BEFORE):
            return None
        return m, -1 if m.group(1) else 1

    def tag_end(ln: str, j: int, depth: int):
        """(index of the tag's `>`, the {...} depth at the line's end); -1 when the tag is not
        closed on this line. A fragment's `>` is part of its match: j already sits past it."""
        k = j - 1 if ln[j - 1:j] == ">" else j
        while k < len(ln):
            ch = ln[k]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            elif ch in "\"'" and not depth:
                q = ln.find(ch, k + 1)
                k = q if q != -1 else len(ln)
            elif ch == ">" and depth <= 0:
                break
            k += 1
        return (k if k < len(ln) else -1), depth

    depth = 0  # JSX elements open at the end of the previous line
    braces: list[int] = [0]  # {...} containers open at the end of the previous line, one count per open element
    prev_text = False  # did the previous line end inside a JSX text run?
    jsx_run = None  # the index in `out` of the run a continuation line joins
    in_tag = None  # a tag opened on an earlier line and not yet closed: (delta, brace depth)
    for ln in text.split("\n"):
        # a string literal, but not a module path: `import { a } from "./x"` / `export * from "./x"` /
        # `import "./x.css"` show the user nothing (`export const OK = "All good"` is a message)
        if not re.match(r"\s*(import|export)\b.*?\bfrom\s+[\"']|\s*import\s+[\"']", ln):
            out.extend(s for m in re.finditer(STR, ln) if (s := (m.group(1) if m.group(1) is not None else m.group(2))).strip())
        ln = re.sub(STR, " ", ln)
        pos, d, runs, is_text = 0, depth, [], False
        last_run = jsx_run
        found = in_tag is not None
        if in_tag is not None:
            # the continuation of a multi-line tag: nothing before its `>` is text
            end, bd = tag_end(ln, 0, in_tag[1])
            if end == -1:
                in_tag = (in_tag[0], bd)
                prev_text, jsx_run = False, None
                continue
            # a self-closing tag closes on its own `/>`, also when that is on a later line; an element
            # that opens here gets its own {...} count, as one that closed on its opening line does
            delta = 0 if in_tag[0] > 0 and ln[end - 1] == "/" else in_tag[0]
            if delta > 0:
                braces.append(0)
            elif delta < 0 and len(braces) > 1:
                braces.pop()
            d, pos, in_tag = d + delta, end + 1, None
        i = 0
        while i < len(ln):
            # a `//` outside every element (and not a URL's) is a comment to the end of the line,
            # whatever the comment holds - a `<Tag>` in it opens nothing. Inside an element `//` is
            # text (`<p>See the //edge case</p>`)
            if d == 0 and ln.startswith("//", i) and not (i and (ln[i - 1] == ":" or ln[i - 1].isalnum())):
                ln = ln[:i]
                break
            o = tag_open(ln, i)
            if not o:
                i += 1
                continue
            m, delta = o
            if i > pos and d > 0:
                seg, braces[-1] = _text_outside_braces(ln[pos:i], braces[-1])
                if seg and _words(seg):  # a hole-only run is not text
                    runs.append(seg)
                    is_text = True
            found = True
            end, bd = tag_end(ln, i + m.end(), 0)
            if end == -1:
                in_tag = (delta, bd)
                break
            if delta > 0 and ln[end - 1] == "/":  # self-closing; `</>` is a closing fragment
                delta = 0
            if delta > 0:
                braces.append(0)  # an element nested in an open container has its own text
            elif delta < 0 and len(braces) > 1:
                braces.pop()
            d, pos, i = d + delta, end + 1, end + 1
        if in_tag is None and ln[pos:].strip() and d > 0:
            seg, braces[-1] = _text_outside_braces(ln[pos:], braces[-1])
            if seg and _words(seg):
                runs.append(seg)
                is_text = True
        if runs:
            # one JSX text node may span lines: a line with no tag continues the previous run
            if prev_text and not found and last_run is not None:
                out[last_run] = out[last_run] + " " + " ".join(runs)
            else:
                out.extend(runs)
                last_run = len(out) - 1
        # the run is open at the line's end when the line ended in text or in holes only (`{" "}`
        # between two text lines is a space); a line that ended on a tag closes it
        prev_text = d > 0 and in_tag is None and ln[pos:].strip() != "" and (is_text or prev_text)
        jsx_run = last_run
        depth = max(0, d)
    joined = norm(" ".join(EXPR + " " + t + " " + EXPR for t in out if t.strip()))
    for _ in range(3):
        joined = joined.replace(HOLE + " ", HOLE).replace(" " + HOLE, HOLE)
        joined = joined.replace(" " + EXPR + " ", EXPR).replace(EXPR + " ", EXPR).replace(" " + EXPR, EXPR)
    return joined.strip(EXPR)


def _view(name: str, text: str) -> str:
    if name.endswith(".py"):
        return _py_string_view(text)
    if name.endswith((".ts", ".tsx", ".js", ".jsx")):
        return _ts_string_view(text)
    return norm(text)


def _words(s: str) -> list[str]:
    """Both sides of the alignment are split the same way - on anything that is not a word
    character - so punctuation never has to be matched: `rule(s):` is `rule s`, `${X:?set` is `X
    set`, `"import` is `import`. A bare quote is a delimiter (the quotes !r puts around a value),
    not a word; an apostrophe inside a word stays."""
    return [w for w in re.split(r"[^\w']+", s) if w and not re.fullmatch(r"['\"]+", w)]


def _expressions(view: str) -> list[list[str]]:
    """The view as one token list per string expression: a word, or a HOLE; consecutive holes
    collapse to one; EXPR ends an expression."""
    out: list[list[str]] = [[]]
    for part in view.split(EXPR):
        for piece in re.split(r"([ " + HOLE + r"]+)", part):
            if not piece or piece == " ":
                continue
            if HOLE in piece:
                if not out[-1] or out[-1][-1] != HOLE:
                    out[-1].append(HOLE)
            else:
                out[-1].extend(_words(piece))
        out.append([])
    return [t for t in out if t]


# --- the doc line ---------------------------------------------------------------------------------

PLACEHOLDER_RE = r"<[^<>]+>|\.{3}|…"


def _doc_tokens(line: str) -> list[str]:
    """A line that quotes a JSON response body is the serializer's output, not a string literal: the
    code holds its keys and values as separate expressions (the envelope keys are dict keys in
    core/scim.py, the detail text is raised in routers/scim.py), so each quoted token is one claim
    of its own. Any other line is one claim."""
    s = line.strip()
    if not _json_body(s):
        return [line]
    # a pure number is the status code, written from a value - never a literal, so not a token
    inner = [t for t in re.findall(r'"([^"]*)"', s) if t.strip() and not t.strip().isdigit()]
    return inner or [line]


def _doc_words(line: str) -> list[str]:
    """The doc line as words, with a PLACEHOLDER wherever the doc itself says a value goes here
    (<placeholder>, ..., ...), and after a leading exception label (`ValueError: message` - the class
    name is the traceback's, not the string's)."""
    s = line.strip()
    label = re.match(r"^([A-Z][A-Za-z]*(?:Error|Exception)):\s*(.*)$", s)
    if label:
        s = label.group(2)
    out: list[str] = []
    for seg in re.split(r"(" + PLACEHOLDER_RE + r")", s):
        if re.fullmatch(PLACEHOLDER_RE, seg or ""):
            if not out or out[-1] != PLACEHOLDER:
                out.append(PLACEHOLDER)
        else:
            out.extend(_words(seg))
    return out


def _json_body(line: str) -> bool:
    s = line.strip()
    return s.startswith("{") or s.startswith("[")


def _is_claim(token: str) -> bool:
    """Is this quoted JSON token a claim about the product's text? A pure placeholder describes a
    value (`"<error type>"`) and is a literal nowhere. A token with words is a claim about those
    words - `<n> fetched` says the product says "fetched"."""
    return any(w != PLACEHOLDER for w in _doc_words(token))


def _aligns(doc: list[str], toks: list[str], strings: list[list[str]]) -> bool:
    """Can the doc's words be read off the view's tokens, in order, starting at any token?
    `strings` is the file's whole strings - each an expression without a hole, as words. A run a
    hole absorbs must be one of them EXACTLY (a constant's value, a dict key, a list element): a
    fragment of a string is not a value the product shows (found in review, 2026-12-25: a sibling
    message reworded but keeping its first words lent them to the hole)."""
    def is_literal(run: list[str]) -> bool:
        return run in strings

    def go(i: int, j: int) -> bool:
        if i == len(doc):
            return True
        if doc[i] == PLACEHOLDER:
            nxt = doc[i + 1] if i + 1 < len(doc) else None
            if nxt is None:
                return True
            # toks[k] is that next doc word itself - continue after it
            for k in range(j, min(len(toks), j + MAX_PLACEHOLDER_SKIP)):
                if toks[k] == nxt and go(i + 2, k + 1):
                    return True
            # or the rest of this expression is holes and the remaining doc words are a constant of
            # this file inlined by name ({GENERATE_HINT}): the expression ends, the literal continues
            if all(t == HOLE for t in toks[j:]):
                rest = [w for w in doc[i:] if w != PLACEHOLDER]
                if rest and is_literal(rest):
                    return True
            return False
        if j >= len(toks):
            return False
        if toks[j] == HOLE:
            # the hole absorbs doc words i..k-1 - only if that run is a literal of this file; a
            # placeholder at the run's edge belongs to the hole's value and is not part of the literal
            for k in range(len(doc), i, -1):
                absorbed = [w for w in doc[i:k] if w != PLACEHOLDER]
                if doc[i:k] and doc[i:k][-1] == PLACEHOLDER and k < len(doc):
                    continue  # a placeholder in the middle of the run: it splits two values
                if not absorbed or not is_literal(absorbed):
                    continue
                if go(i + len(doc[i:k]), j + 1):
                    return True
            return go(i, j + 1)  # an empty hole is fine too
        return toks[j] == doc[i] and go(i + 1, j + 1)
    return any(go(0, j) for j in range(len(toks)))


def _strings(view: str) -> list[list[str]]:
    """The file's whole strings: its expressions that carry no hole, as words."""
    return [e for e in _expressions(view) if HOLE not in e]


def _pin_claim(claim: str, views: dict[str, str]) -> str | None:
    """-> the first file one of whose string expressions carries `claim` (ordered words, a hole only
    for a whole string of the same file); None when none does."""
    doc = _doc_words(claim)
    if not doc:
        return None
    for name, view in views.items():
        if any(_aligns(doc, expr, _strings(view)) for expr in _expressions(view)):
            return name
    return None


def pin(line: str, views: dict[str, str]) -> str | None:
    """-> a file name when every claim the line makes pins; None when one does not. A plain line is
    one claim. A line quoting a JSON response body makes one claim per quoted token: the serializer
    assembles the body from expressions that live in more than one file (the envelope keys are dict
    keys in core/scim.py, the detail text is raised in routers/scim.py), so each token is pinned by
    the same rule a plain line gets - as a phrase, in order, against one expression of one file -
    but on its own. A token that is a pure placeholder (`"<error type>"`) or a pure number describes
    a value and is not a claim. A line that claims nothing returns "no claim" - the caller treats
    that as a block to rewrite or mark, not as a pass. Several files -> "tree"."""
    claims = [c for c in _doc_tokens(line) if _is_claim(c)]
    files = []
    for claim in claims:
        found = _pin_claim(claim, views)
        if found is None:
            return None
        if found not in files:
            files.append(found)
    if not files:
        return "no claim"
    return files[0] if len(files) == 1 else "tree"


# --- the document ---------------------------------------------------------------------------------

def entries(doc: str):
    """(heading, what-you-see region) per ## entry. The operator/dev section is not quoted
    user-visible text and is skipped."""
    for chunk in re.split(r"(?m)^## ", doc)[1:]:
        heading, _, body = chunk.partition("\n")
        if heading.strip().lower().startswith("operator"):
            continue
        yield heading.strip(), body.split("**Cause**")[0]


def blocks(see: str):
    """(reason_or_None, [lines]) for each ```text block; a block is unpinnable when its fence
    carries <!-- unpinnable: ... --> with a reason."""
    for m in re.finditer(r"```text([^\n]*)\n(.*?)```", see, re.S):
        um = re.search(r"<!--\s*unpinnable:\s*(.*?)\s*-->", m.group(1))
        lines = [l.strip() for l in m.group(2).split("\n")]
        lines = [l for l in lines if l and not l.startswith("#")]
        yield (um.group(1).strip() if um else None), lines


# --- tests ----------------------------------------------------------------------------------------

def _views_of(files: dict[str, str]) -> dict[str, str]:
    return {n: _view(n, t) for n, t in files.items()}


def test_doc_exists():
    assert os.path.isfile(DOC), DOC


def test_every_quoted_string_is_in_the_tree():
    views = {n: _view(n, open(os.path.join(ROOT, n), encoding="utf-8", errors="replace").read())
             for n in source_files()}
    doc = open(DOC, encoding="utf-8").read()
    missing, marked, checked = [], [], 0
    for heading, see in entries(doc):
        for reason, lines in blocks(see):
            if reason is not None:
                if not reason:
                    pytest.fail(f"{heading}: an unpinnable marker must carry a reason")
                marked.append((heading, reason))
                continue
            for line in lines:
                checked += 1
                where = pin(line, views)
                if where is None:
                    missing.append(f"{heading}\n      {line}")
                elif where == "no claim":
                    missing.append(f"{heading}\n      {line}\n      (quotes no product text - write the keys or mark the block)")
    assert checked >= 20, f"only {checked} quoted lines read - the parser lost the file's shape"
    assert not missing, ("strings TROUBLESHOOTING.md quotes that no source file carries any more "
                         "(fix the code or the entry; if neither, mark the block "
                         "<!-- unpinnable: <reason> -->):\n  - " + "\n  - ".join(missing))
    # the hatch is for framework output, and it is visible: every marker carries its reason, and
    # the list is bounded - a fourth block is a sign the rule needs a shape, not another marker
    assert len(marked) <= 3, "unpinnable blocks (keep this list short):\n  - " + "\n  - ".join(f"{h}: {r}" for h, r in marked)


def test_the_source_tree_is_found():
    names = source_files()
    assert "backend/app/main.py" in names and "frontend/src/views/Sources.tsx" in names
    assert not any(n.startswith(("docs/", "docs-site/", "SPECS/")) for n in names), "documents must be excluded"
    assert not any(n.endswith(".md") for n in names)
    # tests are not the product: a test's assertion is a second copy of a string, not the string
    assert not any("tests" in n.split("/")[:-1] for n in names), "tests must be excluded"
    assert "backend/tests/test_must_change_password_enforcement.py" not in names


def test_a_string_that_only_a_test_still_quotes_does_not_pin():
    """The leak this test suite must not have: the product dropped a message, one test still
    asserts it, and the doc still quotes it - that must fail. (Seen live on 2026-12-25: deps.py's
    "Password change required" was renamed and the pin held through test_must_change_password_
    enforcement.py until tests were removed from the search space.)"""
    product = {"app/x.py": 'raise HTTPException(403, "Password change needed")'}
    tests = {"tests/test_x.py": 'assert resp.json()["detail"] == "Password change required"'}
    views = _views_of(product)
    assert pin("Password change required", views) is None
    views.update(_views_of(tests))
    assert pin("Password change required", views) is not None  # why the exclusion matters
    assert pin("Password change needed", _views_of(product)) == "app/x.py"


def test_rules_on_the_shapes_the_real_file_has():
    views = _views_of({
        "a.py": 'raise HTTPException(\n'
                '    409, f"Source is referenced by active SoD rule(s): {names}. "\n'
                '         "Deactivate or retarget the rule(s) before deleting the source.")\n'
                'y = ("Clear the connector config and secret before changing source_type "\n'
                '     "(DELETE /api/sources/{id}/connector)")\n'
                'ENV_KEY = "IAG_CONNECTOR_KEY"\n'
                'GENERATE_HINT = "generate one with: python -c \\"...\\""\n'
                'raise RuntimeError(f"{ENV_KEY} is required in env {env!r}. {GENERATE_HINT}")\n'
                'LABELS = ["employee_id", "username", "email"]\n'
                'detail = f"{label} {value!r} is already in use"\n'
                '"""Module docstring: IAG_CONNECTOR_KEY is required in env - not user text."""\n'
                'def f():\n'
                '    """Another docstring: Clear the connector config"""\n',
        "v.tsx": "// a comment alone: the quota was exceeded by a wide margin\n"
                 "import { api } from \"./client\";\n"
                 "const hint = \"Clear the connector config and secret before changing source_type\";\n"
                 "export function P({ me }) {\n"
                 "  return <p className=\"muted\">\n"
                 "    {me?.username} — your password was set or reset by an administrator and must be changed\n"
                 "    before you can continue.\n"
                 "  </p>;\n"
                 "}\n"
                 "const summary = `${n} fetched / +${a} acc / ${u} upd\n"
                 "  / ${e} ent / ${l} linked / miss ${m} / skip ${s}`;\n",
        "c.py": 'ERROR_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:Error"\n'
                'return {"schemas": [ERROR_SCHEMA], "status": str(self.status), "detail": self.detail}\n',
        "r.py": 'ATTR = {"userName": Identity.username}\n'
                'raise ScimError(409, f"{attribute} already exists")\n'
                'raise ScimError(409, "a unique value already exists")\n'
                'raise ScimError(400, f"Invalid request body at {loc}: {msg}")\n',
    })
    # an f-string with a hole, continued by an implicit concatenation
    assert pin("Source is referenced by active SoD rule(s): <rule names>. Deactivate or retarget the rule(s) "
               "before deleting the source.", views) == "a.py"
    # implicit concatenation across lines
    assert pin("Clear the connector config and secret before changing source_type "
               "(DELETE /api/sources/{id}/connector)", views) == "a.py"
    assert pin("Clear the connector config and secret before changing source_type", {"v.tsx": views["v.tsx"]}) == "v.tsx"  # a string literal
    # constants inlined into an f-string: the hole stands for a literal of the same file
    assert pin("IAG_CONNECTOR_KEY is required in env '<env>'. generate one with: python -c \"...\"", views) == "a.py"
    # ...but a docstring that mentions the name is not a literal's value: with the constant renamed
    # the hole has nothing to absorb and the line fails, docstring or no docstring (found in review)
    renamed = {**views, "a.py": _py_string_view(
        'ENV_KEY = "IAG_CONNECTOR_KEY_V2"\nGENERATE_HINT = "generate one with: python -c \\"...\\""\n'
        'raise RuntimeError(f"{ENV_KEY} is required in env {env!r}. {GENERATE_HINT}")\n'
        '"""IAG_CONNECTOR_KEY is required in env - a docstring, not a value."""\n')}
    assert pin("IAG_CONNECTOR_KEY is required in env '<env>'. generate one with: python -c \"...\"", renamed) is None
    # found in review: a sibling message reworded but keeping its first words is an ordinary
    # rot. "a unique value" is a FRAGMENT of the reworded sibling - a hole may not borrow it; the
    # doc's line of the reworded sibling itself fails, line 144 untouched
    sibling = {**views, "r.py": _py_string_view(
        'ATTR = {"userName": Identity.username}\n'
        'raise ScimError(409, f"{attribute} already exists")\n'
        'raise ScimError(409, "a unique value is taken")\n')}
    assert pin("a unique value already exists", sibling) is None
    assert pin("userName already exists", sibling) == "r.py"  # the untouched sibling still pins
    # a rendered example of a value: the doc's 'ui.person' is what {value!r} produced
    assert pin("username <value> is already in use", views) == "a.py"
    # JSX text split across lines with an expression; a multi-line template literal with many
    # interpolations; a comment saying the same words does NOT pin
    assert pin("<username> — your password was set or reset by an administrator and must be changed "
               "before you can continue.", views) == "v.tsx"
    assert pin("<n> fetched / +<n> acc / <n> upd / <n> ent / <n> linked / miss <n> / skip <n>", views) == "v.tsx"
    assert pin("the quota was exceeded by a wide margin", views) is None  # a comment is not user text
    # a rendered example with its values unmarked is NOT pinned: the doc must mark them <n>
    assert pin("12 fetched / +11 acc / 1 upd / 14 ent / 0 linked / miss 0 / skip 1", views) is None
    # a JSON body: one claim per quoted token, each pinned as a phrase by the plain-line rule - the
    # envelope keys are dict keys in c.py, the detail text is an f-string in r.py whose hole stands
    # for a literal of that file; the status code is not a token. "tree": more than one file.
    body = '{"schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"], "status": "409", "detail": "userName already exists"}'
    assert pin(body, views) == "tree"
    # the detail rotted in r.py ("is taken"): the body must fail as a whole (found in review)
    rotted = {k: (v.replace("already exists", "is taken") if k == "r.py" else v) for k, v in views.items()}
    assert pin(body, rotted) is None
    assert pin('{"schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"], "status": "409", "detail": "no such detail anywhere"}',
               views) is None
    # placeholder-only tokens are values, not claims; the keys are claims and must pin like any
    # word - to the file that builds the envelope, not to whatever file happens to say "type"
    env422 = '{"detail": [{"type": "<error type>", "loc": ["<where>", "<field>"], "msg": "<validator message>"}]}'
    assert pin(env422, views) is None  # no file here builds that envelope
    builder = {"m.py": 'return {"detail": [{"type": e["type"], "loc": e["loc"], "msg": e["msg"]}]}'}
    assert pin(env422, {**views, **builder}) == "tree"  # detail also lives in c.py: several files
    assert pin(env422, builder) == "m.py"
    # a value shown unmarked is a claim about those words: "body" is FastAPI's loc value, not IAG's
    assert pin('{"detail": [{"loc": ["body", "<field>"]}]}', builder) is None
    # a hole stands for a value the file holds as a literal: a pure placeholder needs no literal
    assert pin("Invalid request body at <field>: <validator message>", views) == "r.py"
    # negatives
    assert pin("this text is nowhere at all", views) is None
    assert pin("Source is referenced by active SoD rule(s): <rule names>. Delete the rules.", views) is None
    # a hole may NOT stand for words that are not a literal of the file (a renamed constant)
    assert pin("SOMETHING_ELSE is required in env '<env>'.", views) is None
    # code that is not a string (an identifier, a call) does not count
    assert pin("raise HTTPException", views) is None


def test_a_renamed_constant_fails_the_pin():
    """The hole rule is the one that could go loose: prove that a constant whose value changed no
    longer pins the old doc text, and that the new value does."""
    views = _views_of({"a.py": 'ENV_KEY = "IAG_CONNECTOR_KEY_V2"\nraise RuntimeError(f"{ENV_KEY} is required")\n'})
    assert pin("IAG_CONNECTOR_KEY is required", views) is None
    assert pin("IAG_CONNECTOR_KEY_V2 is required", views) == "a.py"


def _pins_and_rots(source: str, doc_line: str, rot: tuple[str, str]) -> None:
    """The .tsx `source` shows `doc_line` (it pins), and with `rot` applied to the source the same
    doc line fails - the two halves of a rot probe, on the view alone."""
    views = _views_of({"v.tsx": source})
    assert pin(doc_line, views) == "v.tsx", (source, _expressions(views["v.tsx"]))
    old, new = rot
    assert source.count(old) == 1
    rotted = _views_of({"v.tsx": source.replace(old, new)})
    assert pin(doc_line, rotted) is None, f"{doc_line!r} still pins after {old!r} -> {new!r}"


def test_a_single_line_jsx_element_is_in_the_view():
    """Found in review (2026-12-25): the text of `<p>plain text here</p>` - open and close on one
    line - was not in the view at all, so a doc line quoting it was reported missing although the
    product shows it. The depth is tracked within the line now, not only at its end."""
    _pins_and_rots("<p>plain text here</p>", "plain text here", ("plain text", "plain words"))
    _pins_and_rots("<p>{label} is already in use</p>", "'<label>' is already in use",
                   ("already in use", "already taken"))
    # an element closed and reopened on one line: two runs, each its own expression
    views = _views_of({"v.tsx": "<p>first text</p><p>second text</p>"})
    assert _expressions(views["v.tsx"]) == [["first", "text"], ["second", "text"]]
    assert pin("first text second text", views) is None  # not one expression


def test_apostrophes_in_jsx_text_are_text():
    """Found in review (2026-12-25): two apostrophes on one JSX text line (`don't worry, it's
    fine`) were read as a quoted string, leaving `t worry, it`. A string literal's quotes must not
    sit inside a word."""
    _pins_and_rots("<p>don't worry, it's fine</p>", "don't worry, it's fine", ("worry", "fret"))
    _pins_and_rots("<p>\n  don't worry, it's fine\n</p>", "don't worry, it's fine", ("worry", "fret"))
    _pins_and_rots("<p>it's your password</p>", "it's your password", ("password", "passphrase"))
    # a real string literal next to JSX text is still a string
    views = _views_of({"v.tsx": 'const h = "Clear the connector config";\nconst x = <p>don\'t</p>;'})
    assert pin("Clear the connector config", views) == "v.tsx"
    assert pin("don't", views) == "v.tsx"


def test_a_hole_only_jsx_run_is_not_an_expression():
    """Found in review (2026-12-25): `<p>{label}</p>` emitted an expression of one hole. Harmless
    while nothing can lend it words; tidy now so it never can."""
    views = _views_of({"v.tsx": "<p>\n  {label}\n</p>\n<p>\n  {name}\n</p>"})
    assert _expressions(views["v.tsx"]) == []
    assert pin("<label>", views) == "no claim"


def test_a_generic_parameter_is_not_a_tag():
    """Found in review (2026-12-26): `request<T>(` was matched as a JSX tag. The element never
    closed, and from there the code read as JSX text - `return toast('never shown')` became the
    expression ['never', 'shown', 'return', 'toast']. A `<` after a word character, `)`, `]`, `.`,
    `,` or a quote opens no tag."""
    views = _views_of({"v.tsx": "async function f() {\n  const r = await request<T>('/x');\n  return toast('never shown');\n}\n"})
    assert _expressions(views["v.tsx"]) == [["x"], ["never", "shown"]], "code after a generic is not text"
    # the closing tag right after a word is a tag: the guard is for opening `<` only
    assert _expressions(_views_of({"v.tsx": "<p>first text</p><p>second text</p>"})["v.tsx"]) == [["first", "text"], ["second", "text"]]


def test_a_comparison_is_not_a_tag():
    """`x<y && y>z` opened no tag under the old regex either (the `<` follows a word); it is here so
    that the spaced form, when it appears, is a known failure and not a silent one: the rest of the
    block reads as text, so a doc line quoting a literal in it pins - and a doc line quoting the
    block's real JSX text is reported missing. Loud either way."""
    views = _views_of({"v.tsx": "if (x<y && y>z) {\n  return toast('never shown');\n}\n"})
    assert _expressions(views["v.tsx"]) == [["never", "shown"]]


def test_a_jsx_run_continues_on_the_next_line_even_after_code():
    """Found in review (2026-12-26): a continuation line was glued to out[-1] - the last expression,
    which is the line's literal when the line carries one, not the JSX run being continued."""
    views = _views_of({"v.tsx": "const x = <p>\n  text\n</p>;\nif (x<y && y>z) {\n  return toast('never shown');\n}\n"})
    assert _expressions(views["v.tsx"]) == [["text"], ["never", "shown"]]
    # the run itself still continues over a plain line
    assert pin("first half and the second half", _views_of({"v.tsx": "<p>\n  first half\n  and the second half\n</p>"})) == "v.tsx"


def test_a_literals_quotes_are_a_pair():
    """Found in review (2026-12-26): `'it is "quoted" here'` emitted the fragment `quoted` as if it
    were a whole string - a doc line could pin on a fragment. The quotes pair, escapes honoured; an
    apostrophe inside "..." does not end the literal."""
    views = _views_of({"v.tsx": "const m = 'it is \"quoted\" here';\nconst n = \"it's fine\";\n"})
    assert _expressions(views["v.tsx"]) == [["it", "is", "quoted", "here"], ["it's", "fine"]]
    assert pin("it is quoted here", views) == "v.tsx"


def test_a_jsx_attribute_literal_is_user_text():
    """A guard, not a fix: 39 attributes in the real tree carry a message (`title="Reminder outbox"`,
    `placeholder="Why is this access being revoked?"`), and they have always been in the view as
    string literals. This test is here so a future view that skips attribute values (a parser would
    by default) fails here instead of losing 39 messages quietly. It passes on the old view too."""
    _pins_and_rots('<Card title="Reminder outbox" onClose={() => { setX(1); }}>\n  <p>body</p>\n</Card>',
                   "Reminder outbox", ("Reminder outbox", "Reminders outbox"))
    views = _views_of({"v.tsx": '<Card title="Reminder outbox" onClose={() => { setX(1); }}>\n  <p>body</p>\n</Card>'})
    assert _expressions(views["v.tsx"]) == [["Reminder", "outbox"], ["body"]], "the handler is not text"


def test_a_slash_slash_inside_jsx_text_is_text():
    """Found in review (2026-12-26): a `//` comment strip applied to every line cut
    `<p>See the //edge case here</p>` to `See the` - a recall regression main's view did not have
    (the three `//` in the tree outside URLs are trailing comments at depth 0, so no doc line moved;
    the next one would have been reported missing). A `//` is a comment outside an element only."""
    views = _views_of({"v.tsx": "<p>See the //edge case here</p>\n<p>\n  Also //here\n</p>\n"})
    assert _expressions(views["v.tsx"]) == [["See", "the", "edge", "case", "here"], ["Also", "here"]]
    assert pin("See the //edge case here", views) == "v.tsx"
    # a trailing comment on a plain JS line is still dropped
    views = _views_of({"v.tsx": 'const w = 56; // id, name column widths\nconst x = <p>text</p>;\n'})
    assert not any("widths" in e for e in _expressions(views["v.tsx"])), "a depth-0 comment read as text"
    # ... to the END of the line, whatever it holds: a `<Tag>` in a depth-0 comment opens nothing
    # (the first cut stopped at the line's first tag, which was the comment's own `<p>`)
    views = _views_of({"v.tsx": 'const a = 1; // <p>not text</p>\nconst m = "Keep me";\n'})
    assert _expressions(views["v.tsx"]) == [["Keep", "me"]]
    assert _expressions(_views_of({"v.tsx": "const x = <p>text</p>; // <b>note</b>\n"})["v.tsx"]) == [["text"]]
    assert _expressions(_views_of({"v.tsx": "if (a < b) { // note <p>x</p>\n}\n"})["v.tsx"]) == []


def test_a_multi_line_expression_containers_code_is_not_text():
    """Found in review (2026-12-26): `{rows.map((r, i) => (` opens a {...} container that
    closes lines later; its opening line and every code line of its body read as JSX text (3 of the
    11 keyword-bearing expressions). The {...} depth is carried across lines, per open element - an
    element nested in the container (`<tr><td>Cell text</td></tr>`) has its own text, which stays."""
    views = _views_of({"v.tsx": "<tbody>\n  {rows.map((r, i) => (\n    <tr key={i}><td>Cell text</td></tr>\n  ))}\n</tbody>\n"})
    assert _expressions(views["v.tsx"]) == [["Cell", "text"]], "the container's code is not text; the nested element's is"
    # a ternary container whose branches are elements: both branches' text stays
    views = _views_of({"v.tsx": "<div>\n  {loading ? (\n    <p>Loading.</p>\n  ) : (\n    <p>No sources yet. Create one.</p>\n  )}\n</div>\n"})
    assert _expressions(views["v.tsx"]) == [["Loading"], ["No", "sources", "yet", "Create", "one"]]
    assert pin("No sources yet. Create one.", views) == "v.tsx"
    # a tag whose attributes span lines, inside the container: the container's count must survive
    # the tag (a reset at a line's end used to zero it, and `(null)}` read `null` as text)
    views = _views_of({"v.tsx": "<p>\n  {items.length > 0 ? (\n    <Row\n      key={items.length}\n    />\n  ) : (null)}\n  tail\n</p>\n"})
    assert _expressions(views["v.tsx"]) == [["tail"]], "the container's count did not survive a multi-line tag"
    # a hole inside a text run still is one hole, and the text around it is text
    views = _views_of({"v.tsx": "<p>\n  {count} items selected\n</p>\n"})
    assert _expressions(views["v.tsx"]) == [[HOLE, "items", "selected"]]
    assert pin("<count> items selected", views) == "v.tsx"


def test_a_fragment_is_an_element():
    """Found in review (2026-12-26): `<>` and `</>` opened and closed nothing to the scanner, so
    with the container depth carried across lines the text DIRECTLY inside a fragment nested in a
    container read as container code - Sources.tsx's Delete dialog lost `and` and `in the catalog`
    (a real message; the 25 pins did not notice). At depth 0 the same blind spot lost text after a
    sibling element on both views since #75. A fragment is a tag now, with its own {...} count."""
    views = _views_of({"v.tsx": "<p>\n  {n != null && (\n    <>\n      and <strong>{n} entitlement</strong>{\" \"}\n      in the catalog\n    </>\n  )}\n</p>\n"})
    assert _expressions(views["v.tsx"]) == [["and"], [HOLE, "entitlement", "in", "the", "catalog"]], "text directly inside a fragment in a container"
    assert pin("and <n> entitlement in the catalog", views) == "v.tsx"
    # at depth 0: text before and after a sibling element is text
    views = _views_of({"v.tsx": "<>\n  Hello there\n  <span>y</span>\n  tail text\n</>\n"})
    assert _expressions(views["v.tsx"]) == [["Hello", "there"], ["y"], ["tail", "text"]]
    # a `<>` is never a generic, and the guard still holds for a `<` after a word or `)`
    assert _expressions(_views_of({"v.tsx": "const a = b<>c;\n"})["v.tsx"]) == []


def test_a_literal_on_an_export_line_is_user_text():
    """Pre-existing on main, named in review (2026-12-26): the import-path skip was every
    line starting with `import`/`export`, so `export const OK = "All good";` showed nothing. The skip
    is the module path now: `... from "./x"`, `import "./x.css"`."""
    views = _views_of({"v.tsx": 'import { a } from "./mod";\nexport * from "./other";\nimport "./x.css";\nexport const OK = "All good";\n'})
    ex = _expressions(views["v.tsx"])
    assert ["All", "good"] in ex, ex
    assert not any("mod" in e or "other" in e or "css" in e for e in ex), "a module path read as text"


def test_the_view_is_measured_on_the_real_tree():
    """The numbers the view was accepted with (2026-12-26, main e28993e -> this view): expressions
    2,026 -> 1,870, of which code read as text (a JS keyword in the expression) 11 -> 8. The 8 are
    product literals with a keyword word in their path or wording, not code: 3 API paths in
    api/client.ts (`/api/identities/import`, `/api/identities/export`, `/api/audit/export`), 1
    placeholder in ApiKeys.tsx (`e.g. siem-export`), 3 user texts in Identities.tsx (`if any`,
    `CSV import` twice), 1 in Remediation.tsx (`catch all`). The one-word literals of type
    annotations on `export` lines (`tone?: "ok" | "warn"`) are in the view since the import-path skip
    was narrowed to `... from "..."`; they are noise a doc line cannot pin on. Ceilings a little
    above today's: a view change that reads more code as text fails here, not in a quieter number
    nobody recomputes."""
    KW = {"const", "let", "return", "function", "async", "await", "import", "export", "if", "else", "try", "catch", "finally"}
    scripts = [n for n in source_files() if n.endswith((".ts", ".tsx"))]
    exprs = {n: _expressions(_view(n, open(os.path.join(ROOT, n), encoding="utf-8", errors="replace").read())) for n in scripts}
    total = sum(len(v) for v in exprs.values())
    by_file = {n.split("/")[-1]: sum(1 for e in v if any(w in KW for w in e)) for n, v in exprs.items()}
    keyword = sum(by_file.values())
    assert total <= 2000, f"the view grew: {total} expressions (1,870 on 2026-12-26)"
    assert keyword <= 20, f"code read as text: {keyword} expressions carry a JS keyword (8 on 2026-12-26)"
    # the 8, by file: a new keyword-bearing expression elsewhere is code read as text
    assert {f: c for f, c in by_file.items() if c} == {"client.ts": 3, "ApiKeys.tsx": 1, "Identities.tsx": 3, "Remediation.tsx": 1}, by_file
    # the largest views stay clean: no function header, no container's code line reads as text
    for name in ("frontend/src/views/Sources.tsx", "frontend/src/components/ui.tsx", "frontend/src/components/DataTable.tsx"):
        assert not any(e and e[0] in ("export", "function", "{", "rows", "resolved", "items") for e in exprs[name]), \
            f"{name}: code reads as text again"
    # real messages that a wrong depth once lost, each an assertion: a ternary's branch, and the
    # text directly inside a fragment nested in a container (the Sources Delete dialog)
    assert any("No" in e and "sources" in e for e in exprs["frontend/src/views/Sources.tsx"]), "a nested element's text was lost"
    assert any("catalog" in e and "in" in e and "the" in e for e in exprs["frontend/src/views/Sources.tsx"]), "the fragment's text was lost"


def test_unpinnable_marker_must_carry_a_reason():
    see = "**What you see** - x\n\n```text <!-- unpinnable: produced by a formatter -->\nfoo\n```\n\n**Cause** - y"
    assert [(r, l) for r, l in blocks(see)] == [("produced by a formatter", ["foo"])]
    see2 = "**What you see** - x\n\n```text <!-- unpinnable: -->\nfoo\n```\n\n**Cause** - y"
    assert [(r, l) for r, l in blocks(see2)] == [("", ["foo"])]
