"""Read and write Org-mode files as nbformat v4 notebooks, in memory.

The design rule is *lossless unless edited*:

* every byte of the Org file that the notebook model cannot represent
  (begin/end lines, header arguments, affiliated keywords, blank-line layout,
  the raw ``#+RESULTS:`` element) is kept in the ``org`` metadata of a cell;
* on save, a part that was not changed in Jupyter is written back verbatim;
  only parts the user actually changed are regenerated.

Mapping
-------
The notebook follows Org's own element model (org-element / the Org manual):

* ``#+begin_src jupyter-<lang>`` (emacs-jupyter's languages, the ones that
  run in a Jupyter kernel) that Org Babel would evaluate unchanged
  -> code cell (body de-indented and comma-unescaped, as Babel does).
  Only src blocks that org-element parses as such count (not text inside
  example/export/comment/verse/src blocks or LaTeX environments, and a
  block must end before the next headline). Header arguments are resolved
  as ob-core does (inherited ``header-args`` properties, ``#+PROPERTY:``,
  the begin line, ``#+header:``). Not code cells: ``:eval no|never``,
  blocks under a ``COMMENT`` headline, and blocks Babel would run with a
  different body than the one written: ``:var``, ``:prologue``/``:epilogue``,
  or noweb references that Babel expands.
* ``#+RESULTS:`` after such a block -> that cell's outputs.
* ``#+begin_src markdown`` without results -> markdown cell holding the
  block body (delimiters kept in metadata).
* Everything else is Org text -> markdown cells, kept verbatim (split at
  headlines). That includes src blocks with no language or another
  language, example/quote/verse/center/comment/export/special blocks; the
  frontend renders them the way Org's HTML export does.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Callable, Optional

import nbformat
from nbformat.v4 import (
    new_code_cell,
    new_markdown_cell,
    new_notebook,
    new_output,
)

# --------------------------------------------------------------------------
# Org syntax (only what we need; deliberately not a full Org parser)
# --------------------------------------------------------------------------
BEGIN_SRC = re.compile(r"^(?P<indent>[ \t]*)#\+begin_src(?:[ \t]+(?P<lang>[^ \t]+))?(?P<args>.*)$", re.I)
END_SRC = re.compile(r"^[ \t]*#\+end_src[ \t]*$", re.I)
HEADLINE = re.compile(r"^\*+[ \t]")
AFFILIATED = re.compile(r"^[ \t]*#\+(name|header|headers|caption|plot|attr_[\w-]+)(\[[^\]]*\])?:", re.I)
RESULTS_KW = re.compile(r"^[ \t]*#\+results(\[[^\]]*\])?:", re.I)
KEYWORD_LINE = re.compile(r"^[ \t]*#\+")
BEGIN_BLOCK = re.compile(r"^[ \t]*#\+begin_(?P<type>[\w-]+)(?P<rest>.*)$", re.I)
DRAWER_START = re.compile(r"^[ \t]*:(?P<name>[\w-]+):[ \t]*$")
DRAWER_END = re.compile(r"^[ \t]*:end:[ \t]*$", re.I)
FIXED_WIDTH = re.compile(r"^[ \t]*:( |$)")
LINK_LINE = re.compile(r"^[ \t]*\[\[(?:file:)?(?P<target>[^\]]+)\](?:\[[^\]]*\])?\][ \t]*$")
EVAL_ARG = re.compile(r"(?:^|[ \t]):eval[ \t]+(?P<eval>[^ \t]+)", re.I)
# "* TODO [#A] COMMENT Title": COMMENT after an optional TODO keyword and
# priority cookie comments out the subtree (no export, no evaluation).
COMMENT_HEADLINE = re.compile(r"^(?P<stars>\*+)[ \t]+(?:[A-Z]+[ \t]+)?(?:\[#\w\][ \t]+)?COMMENT(?:[ \t]|$)")
KERNEL_ARG = re.compile(r"(?:^|[ \t]):kernel[ \t]+(?P<kernel>[^ \t]+)")
HEADER_KW = re.compile(r"^[ \t]*#\+headers?:[ \t]*(?P<args>.*)$", re.I)
PROPERTY_KW = re.compile(r"^[ \t]*#\+property:[ \t]+(?P<name>[^ \t]+)[ \t]*(?P<value>.*)$", re.I)
PLANNING = re.compile(r"^[ \t]*(?:SCHEDULED|DEADLINE|CLOSED):")
PROPERTIES_START = re.compile(r"^[ \t]*:PROPERTIES:[ \t]*$", re.I)
# org-property-re: the name is the shortest non-blank run before ":" that
# is followed by blanks or the end of the line (it may contain ":").
NODE_PROPERTY = re.compile(r"^[ \t]*:(?P<name>\S+?)(?P<plus>\+)?:(?:$|[ \t]+(?P<value>.*?))[ \t]*$")
LATEX_BEGIN = re.compile(r"^[ \t]*\\begin\{(?P<env>[A-Za-z0-9*]+)\}(?:\[.*?\]|\{.*?\})*[ \t]*$")
# Block contents org-element never parses for elements.
VERBATIM_BLOCKS = {"src", "example", "export", "comment", "verse"}
# org-babel-noweb-wrap with the default << >> delimiters.
NOWEB_REF = re.compile(r"<<[^ \t\n](?:[^\n]*?[^ \t\n])?>>")
# org-babel-noweb-p, context :eval
NOWEB_EVAL = {"yes", "no-export", "strip-export", "eval", "strip-tangle"}
NAME_KW = re.compile(r"^[ \t]*#\+name:", re.I)
# Header arguments emacs-jupyter needs to run a block in the right kernel.
SESSION_ARGS = (":session", ":kernel", ":async")
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# Org escapes lines starting with "*" or "#+" (optionally already preceded by
# commas) inside blocks by adding one comma.  See org-escape-code-in-region.
_ESCAPED = re.compile(r"^([ \t]*),(,*(?:\*|#\+))")
_NEEDS_ESCAPE = re.compile(r"^([ \t]*)(,*(?:\*|#\+))")

IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".gif": "image/gif", ".svg": "image/svg+xml"}
MIME_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/svg+xml": "svg"}
# emacs-jupyter's jupyter-org-mime-types, in priority order (image/gif is
# not handled by emacs-jupyter; it is stored like the other images). Types
# outside this list (Plotly, widgets...) cannot be stored in Org, as in
# emacs-jupyter.
MIME_ORDER = ["text/org", "image/svg+xml", "image/jpeg", "image/png", "image/gif",
              "text/html", "text/markdown", "text/latex", "text/plain"]
EXPORT_MIME = {"html": "text/html", "latex": "text/latex", "markdown": "text/markdown", "md": "text/markdown"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024

DEFAULT_LANG = "jupyter-python"
MARKDOWN_LANGS = {"markdown", "md", "gfm"}
KEY = "org"  # metadata namespace

# An "attacher" stores binary output (e.g. a PNG) next to the Org file and
# returns the link target to write.  Signature: (data, extension) -> target.
Attacher = Callable[..., str]  # (data, extension[, file]) -> link target
# A "loader" resolves an Org link target to image bytes, or None.
Loader = Callable[[str], Optional[bytes]]


def unescape(line: str) -> str:
    return _ESCAPED.sub(r"\1\2", line)


def escape(line: str) -> str:
    return _NEEDS_ESCAPE.sub(r"\1,\2", line)


def strip_ansi(text: str) -> str:
    return ANSI.sub("", text)


def _join(value) -> str:
    return "".join(value) if isinstance(value, list) else (value or "")


# --------------------------------------------------------------------------
# Results  <->  outputs
# --------------------------------------------------------------------------
def _element_end(lines: list[str], i: int) -> int:
    """Index one past the Org element starting at lines[i] (results payload)."""
    n = len(lines)
    if i >= n or lines[i].strip() == "":
        return i
    m = BEGIN_BLOCK.match(lines[i])
    if m:
        end = re.compile(r"^[ \t]*#\+end_" + re.escape(m["type"]) + r"[ \t]*$", re.I)
        for j in range(i + 1, n):
            if end.match(lines[j]):
                return j + 1
    if DRAWER_START.match(lines[i]) and not DRAWER_END.match(lines[i]):
        for j in range(i + 1, n):
            if DRAWER_END.match(lines[j]):
                return j + 1
    j = i
    while j < n and lines[j].strip() != "":
        if j > i and (HEADLINE.match(lines[j]) or KEYWORD_LINE.match(lines[j])):
            break
        j += 1
    return max(j, i + 1)


def _element_to_output(elem: list[str], load: Optional[Loader]):
    if not elem:
        return None
    text = "\n".join(elem)
    if all(FIXED_WIDTH.match(l) for l in elem):
        body = "\n".join(re.sub(r"^[ \t]*:( |$)", "", l) for l in elem)
        return new_output("stream", name="stdout", text=body + "\n")
    m = LINK_LINE.match(elem[0]) if len(elem) == 1 else None
    if m and load is not None:
        target = m["target"]
        mime = IMAGE_EXT.get(Path(target).suffix.lower())
        data = load(target) if mime else None
        if data is not None:
            payload = data.decode("utf-8") if mime == "image/svg+xml" else base64.b64encode(data).decode()
            return new_output("display_data", data={mime: payload, "text/plain": f"[[file:{target}]]"})
    b = BEGIN_BLOCK.match(elem[0])
    if b and len(elem) >= 2:
        kind = b["type"].lower()
        inner = "\n".join(unescape(l) for l in elem[1:-1])
        if kind == "example":
            return new_output("stream", name="stdout", text=inner + "\n")
        if kind == "export":
            mime = EXPORT_MIME.get(b["rest"].strip().split(" ")[0].lower())
            if mime:
                return new_output("display_data", data={mime: inner})
    # Anything else is Org content (a table, a paragraph...): a text/org result.
    return new_output("display_data", data={"text/org": text, "text/plain": text})


def results_to_outputs(raw: list[str], load: Optional[Loader] = None) -> list:
    """Turn the raw lines of a results element into nbformat outputs."""
    if not raw:
        return []
    if DRAWER_START.match(raw[0]) and DRAWER_START.match(raw[0])["name"].lower() == "results" \
            and len(raw) >= 2 and DRAWER_END.match(raw[-1]):
        inner, outs, i = raw[1:-1], [], 0
        while i < len(inner):
            if inner[i].strip() == "":
                i += 1
                continue
            j = _element_end(inner, i)
            out = _element_to_output(inner[i:j], load)
            if out is not None:
                outs.append(out)
            i = j
        return outs
    out = _element_to_output(raw, load)
    return [out] if out is not None else []


def _fixed_width(text: str) -> list[str]:
    text = strip_ansi(text).rstrip("\n")
    return [(": " + l) if l else ":" for l in text.split("\n")]


def _merge_streams(outputs: list) -> list:
    merged = []
    for o in outputs:
        if o.get("output_type") == "stream" and merged and merged[-1].get("output_type") == "stream" \
                and merged[-1].get("name") == o.get("name"):
            merged[-1] = dict(merged[-1], text=_join(merged[-1]["text"]) + _join(o["text"]))
        else:
            merged.append(o)
    return merged


def _output_to_element(out, attach: Optional[Attacher]) -> list[str]:
    kind = out.get("output_type")
    if kind == "stream":
        return _fixed_width(_join(out.get("text")))
    if kind == "error":
        return _fixed_width("\n".join(out.get("traceback") or [f"{out.get('ename')}: {out.get('evalue')}"]))
    data = out.get("data") or {}
    mime = next((m for m in MIME_ORDER if m in data), None)
    if mime == "text/org":
        return _ORG_RAW + _join(data[mime]).rstrip("\n").split("\n")
    if mime in MIME_EXT:
        raw = _join(data[mime])
        blob = raw.encode("utf-8") if mime == "image/svg+xml" else base64.b64decode(raw)
        if attach is None:
            return [f": [{mime} output not saved: no attachment directory]"]
        return [f"[[file:{attach(blob, MIME_EXT[mime])}]]"]
    if mime in ("text/html", "text/markdown", "text/latex"):
        body = [escape(l) for l in _join(data[mime]).rstrip("\n").split("\n")]
        return [f"#+begin_export {mime.split('/')[1]}", *body, "#+end_export"]
    if mime == "text/plain":
        return _fixed_width(_join(data["text/plain"]))
    return []


_ORG_RAW = ["\0org"]  # marks a text/org element (see outputs_to_results)


def outputs_to_results(outputs: list, attach: Optional[Attacher] = None) -> list[str]:
    elems = [e for e in (_output_to_element(o, attach) for o in _merge_streams(outputs)) if e]
    if not elems:
        return []
    raw = [e[:1] == _ORG_RAW for e in elems]
    elems = [e[1:] if r else e for e, r in zip(elems, raw)]
    if len(elems) == 1:
        # jupyter-org--insert-nonstream: raw Org that Babel could not remove
        # again (anything but a table) is wrapped in a results drawer.
        table = all(l.lstrip().startswith("|") for l in elems[0] if l.strip())
        return elems[0] if not raw[0] or table else [":results:", *elems[0], ":end:"]
    return [":results:", *[l for e in elems for l in e], ":end:"]


def _normalize(outputs: list) -> list:
    """Comparable form of outputs (ignores execution counts and metadata)."""
    norm = []
    for o in _merge_streams([dict(o) for o in outputs]):
        kind = o.get("output_type")
        if kind == "stream":
            norm.append(("stream", o.get("name"), _join(o.get("text"))))
        elif kind == "error":
            norm.append(("error", o.get("ename"), o.get("evalue"), tuple(o.get("traceback") or ())))
        else:
            data = {k: re.sub(r"\s", "", _join(v)) if k.startswith("image/") and k != "image/svg+xml"
                    else (json.dumps(v, sort_keys=True) if isinstance(v, dict) else _join(v))
                    for k, v in (o.get("data") or {}).items()}
            norm.append(("data", tuple(sorted(data.items()))))
    return norm


# --------------------------------------------------------------------------
# Org text  ->  notebook
# --------------------------------------------------------------------------
def _primary_language(langs: list[str]) -> str:
    # Only emacs-jupyter's languages run in a Jupyter kernel; a plain
    # ``python`` block runs in its own Python process under Org Babel.
    langs = [l for l in langs if l.lower().startswith("jupyter-")]
    if not langs:
        return DEFAULT_LANG
    counts = Counter(langs)
    return max(counts, key=lambda l: (counts[l], -langs.index(l)))


def _balanced_split(string: str) -> list[str]:
    """org-babel-balanced-split on ``((32 9) . 58)``: split at a ``:`` that
    follows a space or tab, outside parentheses and double quotes."""
    parts, cur, depth, quote, i = [], "", 0, False, 0
    while i < len(string):
        ch = string[i]
        if ch == '"' and (i == 0 or string[i - 1] != "\\"):
            quote = not quote
        elif not quote and ch == "(":
            depth += 1
        elif not quote and ch == ")":
            depth = max(depth - 1, 0)
        if (ch == ":" and not quote and depth == 0 and cur and cur[-1] in " \t"):
            parts.append(cur[:-1])
            cur = ""
            i += 1
            continue
        cur += ch
        i += 1
    parts.append(cur)
    return parts


def parse_header_arguments(string: Optional[str]) -> list[tuple[str, Optional[str]]]:
    """org-babel-parse-header-arguments, without evaluating Lisp: a list of
    (":key", value-or-None), ``:var a=1 b=2`` split into one entry per var."""
    if not string or not string.strip():
        return []
    raw = _balanced_split(string)
    pieces = [raw[0]] + [":" + r for r in raw[1:]]
    out = []
    for arg in pieces:
        m = re.match(r"^\s*(\S+)\s+(\S.*?)\s*$", arg)
        if m:
            key, value = m[1], m[2]
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1]
            out.append((key, value))
        elif arg.strip():
            out.append((arg.strip(), None))
    return [(k, v) for k, v in out if k.startswith(":")]


# org-babel-common-header-args-w-values: mutually exclusive :results values
RESULTS_GROUPS = [
    {"file", "list", "vector", "table", "scalar", "verbatim"},
    {"raw", "html", "latex", "org", "code", "pp", "drawer", "link", "graphics"},
    {"replace", "silent", "none", "discard", "append", "prepend"},
    {"output", "value"},
]
# org-babel-default-header-args, as far as Jupyter is concerned
DEFAULT_PARAMS = [(":results", "replace")]


def merge_params(*sources) -> dict:
    """org-babel-merge-params, for what Jupyter needs: a later value of a
    key replaces an earlier one; ``:var`` accumulates (a var of the same
    name is replaced); ``:results`` values accumulate, a new value replacing
    only the values of its own exclusive group."""
    merged: dict = {}
    for source in sources:
        for key, value in source or []:
            key = key.lower()
            if key == ":results":
                results = merged.setdefault(":results", [])
                for v in (value or "").split():
                    group = next((g for g in RESULTS_GROUPS if v in g), set())
                    results[:] = [r for r in results if r not in group and r != v] + [v]
            elif key == ":var":
                if value:
                    name = re.match(r"^([^=\s]+)", value)
                    merged.setdefault(":var", {})[name[1] if name else value] = value
            else:
                merged[key] = value
    return merged


def _generate_file_param(name: Optional[str], params: dict) -> None:
    """org-babel-generate-file-param: the final ``:file`` (``:output-dir``
    prepended; or ``<name>.<file-ext>`` when only ``:file-ext`` is given)."""
    file, ext, out_dir = params.get(":file"), params.get(":file-ext"), params.get(":output-dir")
    def in_dir(f: str) -> str:
        return (out_dir.rstrip("/") + "/" + f) if out_dir else f
    if file:
        params[":file"] = in_dir(file)
    elif name and ext:
        params[":file"] = in_dir(f"{name}.{ext}")


def _never_evaluated(params: dict) -> bool:
    """org-babel-check-confirm-evaluate: ``no``/``never`` refuse evaluation;
    ``query``, ``no-export``... still evaluate interactively."""
    # Compared case-sensitively, as ob-core does: ":eval NO" evaluates.
    return params.get(":eval") in ("no", "never")


def _expanded_differently(params: dict, body: str) -> Optional[str]:
    """Why Babel would run something other than the written body, or None."""
    if params.get(":var"):
        return ":var"
    if params.get(":prologue") or params.get(":epilogue"):
        return ":prologue/:epilogue"
    noweb = (params.get(":noweb") or "").split()
    if any(v in NOWEB_EVAL for v in noweb) and NOWEB_REF.search(body):
        return "noweb"
    return None


def _property_drawer(lines: list[str], i: int, limit: int) -> dict:
    """Node properties of the drawer starting at lines[i], if any:
    name -> [base value or None, *values of NAME+], as org--property-local-values."""
    if i >= limit or not PROPERTIES_START.match(lines[i]):
        return {}
    props: dict = {}
    for j in range(i + 1, limit):
        if DRAWER_END.match(lines[j]):
            return props
        m = NODE_PROPERTY.match(lines[j])
        if m:
            entry = props.setdefault(m["name"].lower(), [None])
            if m["plus"]:
                entry.append(m["value"] or "")
            elif entry[0] is None:
                entry[0] = m["value"] or ""   # the first NAME: line is the base value
    return {}  # no :END: before the limit: not a property drawer


def _next_headline(lines: list[str], i: int, headlines: list[int]) -> int:
    """Index of the first headline after line i (or len(lines))."""
    import bisect
    k = bisect.bisect_right(headlines, i)
    return headlines[k] if k < len(headlines) else len(lines)


def scan(lines: list[str]) -> dict:
    """Find the src blocks org-element would parse, and resolve their header
    arguments as Org Babel does. Returns {begin_index: block info}."""
    headlines = [i for i, l in enumerate(lines) if HEADLINE.match(l)]
    keyword_props: dict = {}         # #+PROPERTY lines, in buffer order
    found, chain = [], []            # chain: [(level, props, commented)]
    top_props: dict = {}
    seen_element = False             # for the zeroth-section property drawer
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if HEADLINE.match(line):
            level = len(line) - len(line.lstrip("*"))
            while chain and chain[-1][0] >= level:
                chain.pop()
            limit = _next_headline(lines, i, headlines)
            j = i + 1
            if j < limit and PLANNING.match(lines[j]):
                j += 1
            commented = bool(COMMENT_HEADLINE.match(line)) or bool(chain and chain[-1][2])
            chain.append((level, _property_drawer(lines, j, limit), commented))
            seen_element = True
            i += 1
            continue
        if not seen_element and line.strip() and not chain:
            if PROPERTIES_START.match(line):
                top_props = _property_drawer(lines, i, _next_headline(lines, i, headlines))
            if not (line.lstrip().startswith("# ") or line.strip() == "#"):
                seen_element = True
        m = BEGIN_BLOCK.match(line)
        if m:
            kind = m["type"].lower()
            limit = _next_headline(lines, i, headlines)
            end_re = re.compile(r"^[ \t]*#\+end_" + re.escape(m["type"]) + r"[ \t]*$", re.I)
            end = next((j for j in range(i + 1, limit) if end_re.match(lines[j])), None)
            if end is not None:
                if kind == "src":
                    found.append((i, end, list(chain)))
                if kind in VERBATIM_BLOCKS:
                    i = end + 1
                    continue
            i += 1
            continue
        m = LATEX_BEGIN.match(line)
        if m:
            limit = _next_headline(lines, i, headlines)
            end_re = re.compile(r"^[ \t]*\\end\{" + re.escape(m["env"]) + r"\}[ \t]*$")
            end = next((j for j in range(i + 1, limit) if end_re.match(lines[j])), None)
            if end is not None:
                i = end + 1
                continue
        m = PROPERTY_KW.match(line)
        if m:
            name, value = m["name"].lower(), m["value"]
            if name.endswith("+"):
                base = name[:-1]
                keyword_props[base] = (keyword_props[base] + " " + value) if base in keyword_props else value
            else:
                keyword_props[name] = value
        i += 1

    def inherited(prop: str, chain) -> Optional[str]:
        """org-entry-get POM PROP 'inherit (org-entry-get-with-inheritance)."""
        value = None
        for props in [c[1] for c in reversed(chain)] + [top_props]:
            v = props.get(prop)
            if v:
                local = " ".join(x for x in v if x is not None)
                value = local + (" " + value if value else "")
                if v[0] is not None:
                    return value
        glob = keyword_props.get(prop)
        if glob is not None:
            value = glob + (" " + value if value else "")
        return value

    blocks = {}
    for begin, end, ch in found:
        b = BEGIN_SRC.match(lines[begin])
        lang = b["lang"] or ""
        headers, k = [], begin - 1
        while k >= 0 and AFFILIATED.match(lines[k]):
            h = HEADER_KW.match(lines[k])
            if h:
                headers.insert(0, h["args"])
            k -= 1
        params = merge_params(
            DEFAULT_PARAMS,
            parse_header_arguments(inherited("header-args", ch)),
            parse_header_arguments(inherited("header-args:" + lang.lower(), ch)) if lang else [],
            parse_header_arguments(b["args"]),
            *[parse_header_arguments(h) for h in headers],
        )
        name = next((m["v"].strip() for m in (re.match(r"^[ \t]*#\+name:[ \t]*(?P<v>.*)$", lines[j], re.I)
                                               for j in range(k + 1, begin)) if m), None)
        _generate_file_param(name, params)
        # What the block inherits (properties and #+PROPERTY lines), as text,
        # so the notebook view can show it: the begin line shows only its own.
        inherits = " ".join(v for v in (inherited("header-args", ch),
                                        inherited("header-args:" + lang.lower(), ch) if lang else None)
                            if v and v.strip())
        blocks[begin] = {"end": end, "lang": lang, "params": params, "inherited": inherits.strip(),
                         "commented": bool(ch and ch[-1][2])}
    blocks[None] = {"params": merge_params(parse_header_arguments(inherited("header-args", []))),
                    "keyword_props": keyword_props, "top_props": top_props, "inherited": inherited}
    return blocks


def _preserves_indentation(begin_line: str) -> bool:
    """The ``-i`` switch (org-src-preserve-indentation for this block):
    Babel runs the body with its indentation. Switches precede the header
    arguments on the begin line."""
    m = BEGIN_SRC.match(begin_line)
    switches = re.split(r"(?:^|[ \t]):", (m["args"] if m else "") or "", maxsplit=1)[0]
    return "-i" in switches.split()


def _block_body(body: list[str], indent: str, preserve: bool = False) -> tuple[list[str], str]:
    """Block content as Org Babel sees it: common indentation removed
    (unless ``preserve``), comma escapes undone. Returns (lines, removed_indentation)."""
    if preserve:
        return [unescape(l) for l in body], ""
    non_blank = [l for l in body if l.strip()]
    common = indent if non_blank and all(l.startswith(indent) for l in non_blank) else ""
    if non_blank:
        extra = min(len(l[len(common):]) - len(l[len(common):].lstrip(" ")) for l in non_blank)
        common += " " * extra
    return [unescape(l[len(common):]) if l.startswith(common) else "" for l in body], common


def _keep_verbatim(org: dict, body: list[str], src: list[str]) -> None:  # mutates org
    """If writing ``src`` back would not reproduce ``body`` byte for byte
    (e.g. an unescaped ``*`` line that Emacs would have escaped), remember
    the original so that an unedited cell is written back unchanged."""
    probe = {k: v for k, v in org.items() if k not in ("affiliated", "body_verbatim")}
    if _wrap_block(probe, "\n".join(src), "")[1:-1] != body:
        org["body_verbatim"] = {"source": "\n".join(src), "lines": body}


def _why_not_run(block: dict, primary: str, body: str) -> Optional[str]:
    """Why a src block is a listing and not a runnable cell (None for a
    block without a language, or a Markdown block: those are just text)."""
    lang = block["lang"]
    if not lang or lang.lower() in MARKDOWN_LANGS:
        return None
    if block["commented"]:
        return "under a COMMENT heading"
    if not lang.lower().startswith("jupyter-"):
        return "not a Jupyter language: Babel runs it outside a kernel"
    if lang != primary:
        return f"needs a {lang[len('jupyter-'):]} kernel"
    if _never_evaluated(block["params"]):
        return f":eval {block['params'][':eval']}"
    why = _expanded_differently(block["params"], body)
    return f"{why}: Babel runs a different body" if why else None


def _find_unit(lines: list[str], end: int):
    """For a src block ending at lines[end], return (end_idx, gap, kw_idx, res_end)."""
    n = len(lines)
    k = end + 1
    while k < n and lines[k] == "":
        k += 1
    if k < n and RESULTS_KW.match(lines[k]):
        return end, k - end - 1, k, _element_end(lines, k + 1)
    return end, 0, None, end + 1


def reads(text: str, load: Optional[Loader] = None) -> nbformat.NotebookNode:
    """Parse Org text into an nbformat v4 notebook.

    ``load`` resolves image link targets found in results (see manager).
    """
    nbmeta = {"newline": "\n", "bom": False}
    if text.startswith("\ufeff"):
        nbmeta["bom"], text = True, text[1:]
    if "\r\n" in text:
        nbmeta["newline"], text = "\r\n", text.replace("\r\n", "\n")
    final_newline = text.endswith("\n")
    lines = text.split("\n")
    if final_newline:
        lines.pop()

    # First pass: the src blocks Org parses, with resolved header arguments.
    blocks = scan(lines)
    langs = [b["lang"] for k, b in blocks.items() if k is not None and b["lang"]]
    primary = _primary_language(langs)

    def runnable(begin: int) -> bool:
        b = blocks[begin]
        body = "\n".join(_block_body(lines[begin + 1:b["end"]], BEGIN_SRC.match(lines[begin])["indent"],
                                      _preserves_indentation(lines[begin]))[0])
        return (b["lang"] == primary and not b["commented"]
                and not _never_evaluated(b["params"])
                and _expanded_differently(b["params"], body) is None)

    run = {k for k in blocks if k is not None and runnable(k)}
    # One kernel per notebook: the :kernel of the first block that runs,
    # else what a block of the primary language at the top would get.
    first = min(run) if run else None
    kernel = (blocks[first]["params"] if first is not None else merge_params(
        parse_header_arguments(blocks[None]["inherited"]("header-args", [])),
        parse_header_arguments(blocks[None]["inherited"]("header-args:" + primary.lower(), [])),
    )).get(":kernel")

    cells, pending, prose, prose_bb = [], 0, None, 0
    listings: list = []   # src blocks that stay in the current prose cell

    def flush():
        nonlocal pending, prose, listings
        if prose is None:
            return
        k = len(prose)
        while k and prose[k - 1] == "":
            k -= 1
        pending = len(prose) - k
        if k:
            meta = {"blank_before": prose_bb}
            if listings:
                meta["listings"] = listings
            cells.append(new_markdown_cell("\n".join(prose[:k]), metadata={KEY: meta}))
        prose, listings = None, []

    def listing_info(begin: int) -> dict:
        b, m = blocks[begin], BEGIN_SRC.match(lines[begin])
        body = "\n".join(_block_body(lines[begin + 1:b["end"]], m["indent"], _preserves_indentation(lines[begin]))[0])
        info = {"lang": b["lang"], "args": " ".join((m["args"] or "").split())}
        if b["inherited"]:
            info["inherited"] = b["inherited"]
        why = _why_not_run(b, primary, body)
        if why:
            info["not_run"] = why
        return info

    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        unit = _find_unit(lines, blocks[i]["end"]) if i in blocks else None
        if unit:
            # Only blocks Org Babel would run, unchanged, in this kernel
            # become code cells; Markdown blocks become Markdown cells. Every
            # other block is Org text and stays in the prose, rendered the
            # way Org exports it.
            blang = blocks[i]["lang"]
            markdown_block = blang.lower() in MARKDOWN_LANGS and unit[2] is None
            if not (i in run or markdown_block):
                unit = None
        if unit:
            end, gap, kw_idx, res_end = unit
            # Affiliated keywords directly above the block belong to it.
            affiliated = []
            while prose and AFFILIATED.match(prose[-1]):
                affiliated.insert(0, prose.pop())
            bb = pending
            if prose is not None:
                if any(prose):
                    flush()
                    bb = pending
                else:  # prose consisted only of the affiliated lines
                    bb, prose, listings = prose_bb, None, []
            pending = 0
            begin = BEGIN_SRC.match(line)
            org = {"blank_before": bb, "affiliated": affiliated, "begin": line, "end": lines[end]}
            lang = begin["lang"] or ""
            body = lines[i + 1:end]
            src, org["body_indent"] = _block_body(body, begin["indent"], _preserves_indentation(line))
            _keep_verbatim(org, body, src)
            if lang.lower() in MARKDOWN_LANGS and kw_idx is None:
                # A Markdown block is prose: show it as a Markdown cell, without
                # the #+begin_src/#+end_src lines (kept here, restored on save).
                org["kind"] = "markdown-src"
                cell = new_markdown_cell("\n".join(src), metadata={KEY: org})
            else:
                params = blocks[i]["params"]
                handling = [r for r in params.get(":results", []) if r in RESULTS_GROUPS[2]]
                if handling and handling[-1] != "replace":
                    org["results_handling"] = handling[-1]
                if params.get(":file"):
                    org["file"] = params[":file"]
                # Session arguments set on this block itself (not inherited):
                # a new cell typed next to it gets them, so emacs-jupyter
                # runs it in the same session.
                own = merge_params(parse_header_arguments(begin["args"]),
                                   *[parse_header_arguments(h["args"]) for h in map(HEADER_KW.match, affiliated) if h])
                own = {k: own[k] for k in SESSION_ARGS if own.get(k)}
                if own:
                    org["session_args"] = own
                if blocks[i]["inherited"]:
                    org["inherited"] = blocks[i]["inherited"]
                outputs = []
                if kw_idx is not None:
                    raw = lines[kw_idx + 1:res_end]
                    org.update(results_gap=gap, results_keyword=lines[kw_idx], results_raw=raw)
                    outputs = results_to_outputs(raw, load)
                cell = new_code_cell("\n".join(src), metadata={KEY: org}, outputs=outputs)
            cells.append(cell)
            i = res_end
            continue
        if prose is None:
            if line == "":
                pending += 1
            else:
                prose, prose_bb, pending = [line], pending, 0
        elif HEADLINE.match(line):
            flush()
            prose, prose_bb, pending = [line], pending, 0
        else:
            prose.append(line)
        if i in blocks:   # a src block that stays Org text: a listing
            listings.append(listing_info(i))
        i += 1
    flush()

    nbmeta.update(trailing_blank=pending, final_newline=final_newline, primary_lang=primary)
    lang = re.sub(r"^jupyter-", "", primary, flags=re.I)
    if lang.lower() == "ipython":
        lang = "python"
    kernel = kernel or ("python3" if lang.lower() == "python" else lang)
    nb = new_notebook(cells=cells, metadata={
        "kernelspec": {"name": kernel, "display_name": kernel, "language": lang},
        "language_info": {"name": lang},
        KEY: nbmeta,
    })
    return nb


# --------------------------------------------------------------------------
# Notebook  ->  Org text
# --------------------------------------------------------------------------
def _wrap_block(org: dict, source: str, default_begin: str) -> list[str]:
    """Affiliated keywords + begin line + escaped, re-indented body + end line."""
    begin = org.get("begin") or default_begin
    end = org.get("end") or "#+end_src"
    indent = org.get("body_indent")
    if indent is None:
        m = BEGIN_SRC.match(begin)
        indent = m["indent"] if m else ""
    verbatim = org.get("body_verbatim")
    if verbatim and verbatim["source"] == source:
        return [*org.get("affiliated", []), begin, *verbatim["lines"], end]
    lines = source.split("\n") if source else []
    if (org.get("begin") is None or org.get("new")) and lines and lines[-1] == "":
        lines.pop()  # new cell typed in Jupyter: a final newline is not a blank line
    body = [(indent + escape(l)) if l else "" for l in lines]
    return [*org.get("affiliated", []), begin, *body, end]


def _cell_lines(cell, primary: str, attach: Optional[Attacher], load: Optional[Loader]) -> list[str]:
    org = (cell.get("metadata") or {}).get(KEY) or {}
    source = _join(cell.get("source"))
    kind = cell.get("cell_type")
    # Block bodies are kept exactly (a trailing blank line before #+end_src
    # is content); prose loses trailing newlines, which are layout.
    if kind == "markdown" and org.get("kind") == "markdown-src":
        return _wrap_block(org, source, "#+begin_src markdown")
    if kind != "code":
        source = source.rstrip("\n")
        return source.split("\n") if source else []
    if (not org or org.get("new")) and not source.strip() and not cell.get("outputs"):
        return []  # blank cell created in Jupyter (e.g. by Shift+Enter): not worth a block

    out = _wrap_block(org, source, f"#+begin_src {primary}")

    outputs = cell.get("outputs") or []
    raw = org.get("results_raw")
    handling = org.get("results_handling", "replace")
    if org.get("file") and attach is not None:
        attach = _attach_to(attach, org["file"])
    if raw is not None and _normalize(results_to_outputs(raw, load)) == _normalize(outputs):
        res = raw  # unchanged since read: keep the exact original text
    elif handling in ("silent", "none", "discard"):
        res = raw  # Babel inserts no results: whatever the file had stays
    elif outputs:
        new = outputs_to_results(outputs, attach) or None
        if new and raw and handling == "append":
            res = raw + new   # org-babel-insert-result: after the existing result
        elif new and raw and handling == "prepend":
            res = new + raw
        else:
            res = new
    else:
        res = None  # outputs cleared in Jupyter -> results removed
    if res is not None:
        out += [""] * org.get("results_gap", 1)
        out += [org.get("results_keyword") or "#+RESULTS:", *res]
    return out


def _attach_to(attach: Attacher, file: str) -> Attacher:
    """An attacher that stores the (first) image at the block's ``:file``."""
    def attach_file(data: bytes, ext: str) -> str:
        return attach(data, ext, file)  # type: ignore[call-arg]
    return attach_file


def _new_block_begin(primary: str, session_args: dict) -> str:
    args = " ".join(f"{k} {v}" for k, v in session_args.items())
    return f"#+begin_src {primary}" + (f" {args}" if args else "")


def _deduplicate(cells: list, primary: str) -> list:
    """Cells as Org will be written: a block copied in Jupyter (split, copy and
    paste) keeps its header line but not the original's ``#+name`` or results,
    since Org names must be unique; a new block gets its neighbour's session
    arguments."""
    out, names = [], set()
    session = [((c.get("metadata") or {}).get(KEY) or {}).get("session_args")
               if c.get("cell_type") == "code" and ((c.get("metadata") or {}).get(KEY) or {}).get("begin")
               else None for c in cells]
    for i, cell in enumerate(cells):
        org = (cell.get("metadata") or {}).get(KEY) or {}
        if cell.get("cell_type") == "code" and not org.get("begin"):
            near = next((session[j] for j in list(range(i - 1, -1, -1)) + list(range(i + 1, len(cells)))
                         if session[j] is not None), None)
            if near:
                cell = copy.deepcopy(cell)
                o = cell.setdefault("metadata", {}).setdefault(KEY, {})
                o.update(begin=_new_block_begin(primary, near), new=True)
        elif org.get("begin"):
            own = [l for l in org.get("affiliated", []) if NAME_KW.match(l)]
            key = tuple(l.split(":", 1)[1].strip() for l in own)
            if own and key in names:
                cell = copy.deepcopy(cell)
                o = cell["metadata"][KEY]
                o["affiliated"] = [l for l in o.get("affiliated", []) if not NAME_KW.match(l)]
                o.pop("results_raw", None)
                if o.get("results_keyword"):
                    o["results_keyword"] = "#+RESULTS:"
            elif own:
                names.add(key)
        out.append(cell)
    return out


def writes(nb, attach: Optional[Attacher] = None, load: Optional[Loader] = None) -> str:
    """Serialize a notebook (as produced by :func:`reads`, or edited) to Org."""
    meta = (nb.get("metadata") or {}).get(KEY) or {}
    primary = meta.get("primary_lang") or DEFAULT_LANG
    lines: list[str] = []
    for cell in _deduplicate(list(nb.get("cells", [])), primary):
        org = (cell.get("metadata") or {}).get(KEY) or {}
        cl = _cell_lines(cell, primary, attach, load)
        if not cl:
            continue
        bb = org.get("blank_before", 0 if not lines else 1)
        lines += [""] * bb + cl
    lines += [""] * meta.get("trailing_blank", 0)
    text = "\n".join(lines)
    if meta.get("final_newline", True):
        text += "\n"
    if meta.get("newline") == "\r\n":
        text = text.replace("\n", "\r\n")
    if meta.get("bom"):
        text = "\ufeff" + text
    return text


# --------------------------------------------------------------------------
# File-system helpers used by the contents manager
# --------------------------------------------------------------------------
def make_loader(org_dir: Path, root: Path) -> Loader:
    """Load image links relative to ``org_dir``, never outside ``root``."""
    root = root.resolve()

    def load(target: str) -> Optional[bytes]:
        try:
            p = (org_dir / Path(target).expanduser()).resolve()
            if not p.is_relative_to(root) or not p.is_file() or p.stat().st_size > MAX_IMAGE_BYTES:
                return None
            return p.read_bytes()
        except (OSError, ValueError):
            return None

    return load


def make_attacher(org_dir: Path, root: Path, subdir: str = ".ob-jupyter") -> Attacher:
    """Store outputs content-addressed in ``org_dir/subdir`` (emacs-jupyter layout)."""
    root = root.resolve()

    def attach(data: bytes, ext: str, file: Optional[str] = None) -> str:
        if file:
            # The block's :file, relative to the Org file, as Babel writes it.
            target = (org_dir / Path(file).expanduser()).resolve()
            if not target.is_relative_to(root):
                raise PermissionError(f"refusing to write outputs outside the server root: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            return file
        d = (org_dir / subdir).resolve()
        if not d.is_relative_to(root):
            raise PermissionError(f"refusing to write outputs outside the server root: {d}")
        d.mkdir(parents=True, exist_ok=True)
        name = f"{hashlib.sha1(data).hexdigest()}.{ext}"
        target = d / name
        if not target.exists():
            target.write_bytes(data)
        return f"./{subdir}/{name}"

    return attach
