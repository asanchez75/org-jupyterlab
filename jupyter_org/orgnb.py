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

* ``#+begin_src <kernel language>`` that Org Babel would evaluate
  -> code cell (body de-indented and comma-unescaped, as Babel does).
  Not evaluated, hence not code cells: ``:eval no|never`` (block or file
  ``#+PROPERTY: header-args``) and blocks under a ``COMMENT`` headline.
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
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# Org escapes lines starting with "*" or "#+" (optionally already preceded by
# commas) inside blocks by adding one comma.  See org-escape-code-in-region.
_ESCAPED = re.compile(r"^([ \t]*),(,*(?:\*|#\+))")
_NEEDS_ESCAPE = re.compile(r"^([ \t]*)(,*(?:\*|#\+))")

IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".gif": "image/gif", ".svg": "image/svg+xml"}
MIME_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/svg+xml": "svg"}
EXPORT_MIME = {"html": "text/html", "latex": "text/latex", "markdown": "text/markdown", "md": "text/markdown"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024

DEFAULT_LANG = "jupyter-python"
MARKDOWN_LANGS = {"markdown", "md", "gfm"}
KEY = "org"  # metadata namespace

# An "attacher" stores binary output (e.g. a PNG) next to the Org file and
# returns the link target to write.  Signature: (data, extension) -> target.
Attacher = Callable[[bytes, str], str]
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
    return new_output("display_data", data={"text/plain": text})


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
    for mime, ext in MIME_EXT.items():
        if mime in data:
            raw = _join(data[mime])
            blob = raw.encode("utf-8") if mime == "image/svg+xml" else base64.b64decode(raw)
            if attach is None:
                return [f": [{mime} output not saved: no attachment directory]"]
            return [f"[[file:{attach(blob, ext)}]]"]
    for kind_name, mime in (("html", "text/html"), ("latex", "text/latex"), ("markdown", "text/markdown")):
        if mime in data:
            body = [escape(l) for l in _join(data[mime]).rstrip("\n").split("\n")]
            return [f"#+begin_export {kind_name}", *body, "#+end_export"]
    if "text/plain" in data:
        return _fixed_width(_join(data["text/plain"]))
    return []


def outputs_to_results(outputs: list, attach: Optional[Attacher] = None) -> list[str]:
    elems = [e for e in (_output_to_element(o, attach) for o in _merge_streams(outputs)) if e]
    if not elems:
        return []
    if len(elems) == 1:
        return elems[0]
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
    langs = [l for l in langs if l.lower() not in MARKDOWN_LANGS]  # prose, never a kernel
    if not langs:
        return DEFAULT_LANG
    counts = Counter(langs)
    jup = [l for l in counts if l.lower().startswith("jupyter-")]
    pool = jup or [l for l in counts if l.lower() in ("python", "ipython")] or list(counts)
    return max(pool, key=lambda l: (counts[l], -langs.index(l)))


def _header_arg(lines: list[str], primary: str, arg: re.Pattern, group: str) -> dict:
    """A header argument from the src blocks of ``primary`` and from the
    file's ``#+PROPERTY: header-args[:lang]`` lines (later lines win)."""
    found = {"block": None, "lang": None, "generic": None}
    prop = re.compile(r"^[ \t]*#\+property:[ \t]+header-args(?::(?P<lang>[^ \t]+))?[ \t]", re.I)
    for line in lines:
        m = arg.search(line)
        if not m:
            continue
        b = BEGIN_SRC.match(line)
        p = prop.match(line)
        if b and b["lang"] == primary:
            found["block"] = found["block"] or m[group]
        elif p and p["lang"] and p["lang"].lower() == primary.lower():
            found["lang"] = m[group]
        elif p and not p["lang"]:
            found["generic"] = m[group]
    return found


def _never_evaluated(begin_line: str, file_default: Optional[str]) -> bool:
    """True when Org Babel refuses to evaluate the block (``:eval no`` or
    ``never``; ``query``, ``no-export``... still evaluate interactively)."""
    m = EVAL_ARG.search(begin_line)
    value = (m["eval"] if m else file_default) or ""
    return value.lower() in ("no", "never")


def _kernel_name(lines: list[str], primary: str) -> Optional[str]:
    """``:kernel`` with Org Babel's precedence: the block's own header
    arguments, then ``#+PROPERTY: header-args:<lang>``, then generic
    ``#+PROPERTY: header-args``. Subtree property drawers are ignored."""
    found = _header_arg(lines, primary, KERNEL_ARG, "kernel")
    return found["block"] or found["lang"] or found["generic"]


def _block_body(body: list[str], indent: str) -> tuple[list[str], str]:
    """Block content as Org Babel sees it: common indentation removed,
    comma escapes undone. Returns (lines, removed_indentation)."""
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


def _find_unit(lines: list[str], i: int):
    """If lines[i] opens a complete src block, return (end_idx, gap, kw_idx, res_end)."""
    if not BEGIN_SRC.match(lines[i]):
        return None
    n = len(lines)
    j = i + 1
    while j < n and not END_SRC.match(lines[j]):
        j += 1
    if j >= n:
        return None  # unterminated: Org treats it as a paragraph, so do we
    end = j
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

    # First pass: language of every complete src block -> kernel language.
    langs = [m["lang"] for m in map(BEGIN_SRC.match, lines) if m and m["lang"]]
    primary = _primary_language(langs)
    kernel = _kernel_name(lines, primary)
    evals = _header_arg(lines, primary, EVAL_ARG, "eval")
    eval_default = evals["lang"] or evals["generic"]

    cells, pending, prose, prose_bb = [], 0, None, 0

    def flush():
        nonlocal pending, prose
        if prose is None:
            return
        k = len(prose)
        while k and prose[k - 1] == "":
            k -= 1
        pending = len(prose) - k
        if k:
            cells.append(new_markdown_cell("\n".join(prose[:k]), metadata={KEY: {"blank_before": prose_bb}}))
        prose = None

    i, n = 0, len(lines)
    comment_level = 0  # level of the enclosing COMMENT headline, 0 if none
    while i < n:
        line = lines[i]
        h = HEADLINE.match(line)
        if h:
            level = len(line) - len(line.lstrip("*"))
            if comment_level and level <= comment_level:
                comment_level = 0
            if not comment_level and COMMENT_HEADLINE.match(line):
                comment_level = level
        unit = _find_unit(lines, i)
        if unit:
            # Only blocks Org Babel would run become code cells; Markdown
            # blocks become Markdown cells. Every other block (no language,
            # another language, :eval no, COMMENT subtree) is Org text and
            # stays in the prose, rendered the way Org exports it.
            b = BEGIN_SRC.match(line)
            blang = (b["lang"] or "")
            runnable = (blang == primary and not comment_level
                        and not _never_evaluated(line, eval_default))
            markdown_block = blang.lower() in MARKDOWN_LANGS and unit[2] is None
            if not (runnable or markdown_block):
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
                    bb, prose = prose_bb, None
            pending = 0
            begin = BEGIN_SRC.match(line)
            org = {"blank_before": bb, "affiliated": affiliated, "begin": line, "end": lines[end]}
            lang = begin["lang"] or ""
            body = lines[i + 1:end]
            src, org["body_indent"] = _block_body(body, begin["indent"])
            _keep_verbatim(org, body, src)
            if lang.lower() in MARKDOWN_LANGS and kw_idx is None:
                # A Markdown block is prose: show it as a Markdown cell, without
                # the #+begin_src/#+end_src lines (kept here, restored on save).
                org["kind"] = "markdown-src"
                cell = new_markdown_cell("\n".join(src), metadata={KEY: org})
            else:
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
    if org.get("begin") is None and lines and lines[-1] == "":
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
    if not org and not source.strip() and not cell.get("outputs"):
        return []  # blank cell created in Jupyter (e.g. by Shift+Enter): not worth a block

    out = _wrap_block(org, source, f"#+begin_src {primary}")

    outputs = cell.get("outputs") or []
    raw = org.get("results_raw")
    if raw is not None and _normalize(results_to_outputs(raw, load)) == _normalize(outputs):
        res = raw  # unchanged since read: keep the exact original text
    elif outputs:
        res = outputs_to_results(outputs, attach) or None
    else:
        res = None  # outputs cleared in Jupyter -> results removed
    if res is not None:
        out += [""] * org.get("results_gap", 1)
        out += [org.get("results_keyword") or "#+RESULTS:", *res]
    return out


def writes(nb, attach: Optional[Attacher] = None, load: Optional[Loader] = None) -> str:
    """Serialize a notebook (as produced by :func:`reads`, or edited) to Org."""
    meta = (nb.get("metadata") or {}).get(KEY) or {}
    primary = meta.get("primary_lang") or DEFAULT_LANG
    lines: list[str] = []
    for cell in nb.get("cells", []):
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

    def attach(data: bytes, ext: str) -> str:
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
