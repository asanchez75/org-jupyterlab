"""Round-trip, edit and adversarial tests for the Org <-> notebook mapping."""

import base64
import copy
from pathlib import Path

import nbformat
import pytest

from jupyter_org import orgnb

HERE = Path(__file__).parent

# Inputs chosen to break a naive implementation.
CORPUS = {
    "user_file": (HERE.parent / "main.org").read_text() if (HERE.parent / "main.org").exists() else "* x\n",
    "empty": "",
    "only_newline": "\n",
    "no_final_newline": "* A\ntext",
    "crlf": "* A\r\n\r\n#+begin_src jupyter-python\r\nx = 1\r\n#+end_src\r\n",
    "bom": "\ufeff#+TITLE: t\n",
    "leading_and_trailing_blanks": "\n\n* A\n\n\n",
    "adjacent_blocks": "#+begin_src jupyter-python\na\n#+end_src\n#+begin_src jupyter-python\nb\n#+end_src\n",
    "uppercase_and_args": "#+NAME: foo\n#+HEADER: :session s\n#+BEGIN_SRC jupyter-python :results output :exports both\nprint(1)\n#+END_SRC\n\n#+RESULTS: foo\n: 1\n",
    "escaped_lines": "#+begin_src jupyter-python\n,* not a headline\n,#+end_src\n  ,*args, = f()\n,,*x\n#+end_src\n",
    "indented_in_list": "- item\n  #+begin_src jupyter-python\n    if x:\n        y()\n  #+end_src\n",
    "unterminated": "#+begin_src jupyter-python\nx = 1\n* Heading\n",
    "foreign_language": "#+begin_src sh\nls\n#+end_src\n\n#+RESULTS:\n: a\n\n#+begin_src jupyter-python\n1\n#+end_src\n",
    "results_drawer": "#+begin_src jupyter-python\nprint(1); 2\n#+end_src\n\n#+RESULTS:\n:results:\n: 1\n: 2\n:end:\n",
    "results_example": "#+begin_src jupyter-python\nx\n#+end_src\n\n#+RESULTS:\n#+begin_example\na\n,* b\n#+end_example\n",
    "results_table": "#+begin_src jupyter-python\nx\n#+end_src\n\n#+RESULTS:\n| a | b |\n|---+---|\n| 1 | 2 |\n\ntext\n",
    "empty_results": "#+begin_src jupyter-python\nx\n#+end_src\n\n#+RESULTS:\n\n* Next\n",
    "results_hash": "#+begin_src jupyter-python :cache yes\nx\n#+end_src\n\n#+RESULTS[abc123]:\n: 1\n",
    "src_without_lang": "#+begin_src\nfoo\n#+end_src\n",
    "whitespace_only_lines": "text \n   \n\t\n#+begin_src jupyter-python\nx\n   \ny\n#+end_src\n",
    "example_containing_src": "#+begin_example\n,#+begin_src jupyter-python\nx\n,#+end_src\n#+end_example\n",
    "headline_like_text": "*bold* at start\n* Real headline\n** Sub\nbody\n",
    "affiliated_only_before_block": "* H\n#+name: a\n#+begin_src jupyter-python\n1\n#+end_src\n",
    "markdown_block": "* Q\n#+begin_src markdown\n# Title\n,* not a headline\n**bold** and `code`\n\n```sh\nls\n```\n\n#+end_src\n\ntext\n",
    "markdown_block_indented_named": "- x\n  #+NAME: md\n  #+begin_src md\n    - item\n  #+end_src\n",
    "markdown_block_with_results": "#+begin_src markdown\nx\n#+end_src\n\n#+RESULTS:\n: x\n",
    "code_block_trailing_blank": "#+begin_src jupyter-python\nx = 1\n\n#+end_src\n",
    "unicode": "* Ünïcödé 🎉\n#+begin_src jupyter-python\nprint('é')\n#+end_src\n",
}


@pytest.mark.parametrize("name", sorted(CORPUS))
def test_byte_identical_roundtrip(name):
    text = CORPUS[name]
    nb = orgnb.reads(text)
    nbformat.validate(nb)
    assert orgnb.writes(nb) == text


@pytest.mark.parametrize("name", sorted(CORPUS))
def test_roundtrip_survives_json(name):
    """The browser sends the notebook back as JSON; that must not lose anything."""
    nb = orgnb.reads(CORPUS[name])
    back = nbformat.reads(nbformat.writes(nb), as_version=4)
    assert orgnb.writes(back) == CORPUS[name]


@pytest.mark.parametrize("name", sorted(CORPUS))
def test_parse_is_stable(name):
    once = orgnb.writes(orgnb.reads(CORPUS[name]))
    assert orgnb.writes(orgnb.reads(once)) == once


def test_cells_of_user_like_file():
    nb = orgnb.reads(CORPUS["uppercase_and_args"])
    (code,) = nb.cells
    assert code.cell_type == "code" and code.source == "print(1)"
    assert code.outputs[0]["text"] == "1\n"


def test_escapes_are_removed_for_the_kernel():
    nb = orgnb.reads(CORPUS["escaped_lines"])
    assert nb.cells[0].source == "* not a headline\n#+end_src\n  *args, = f()\n,*x"


def test_indentation_is_removed_for_the_kernel():
    nb = orgnb.reads(CORPUS["indented_in_list"])
    code = [c for c in nb.cells if c.cell_type == "code"][0]
    assert code.source == "if x:\n    y()"


def test_other_language_block_is_org_text_not_a_cell_of_its_own():
    nb = orgnb.reads(CORPUS["foreign_language"])
    assert [c.cell_type for c in nb.cells] == ["markdown", "code"]
    assert nb.cells[0].source.startswith("#+begin_src sh\nls\n#+end_src")
    assert nb.metadata.kernelspec.name == "python3"


@pytest.mark.parametrize("text", [
    "#+begin_src jupyter-python :eval no\nrm_everything()\n#+end_src\n",
    "#+begin_src jupyter-python :eval never\nrm_everything()\n#+end_src\n",
    "#+PROPERTY: header-args:jupyter-python :eval never\n#+begin_src jupyter-python\nrm_everything()\n#+end_src\n",
    "* COMMENT Old stuff\n#+begin_src jupyter-python\nrm_everything()\n#+end_src\n",
    "* TODO [#A] COMMENT Old stuff\n** Child\n#+begin_src jupyter-python\nrm_everything()\n#+end_src\n",
    "#+begin_src\nno language\n#+end_src\n",
])
def test_blocks_org_babel_never_runs_are_not_code_cells(text):
    nb = orgnb.reads(text)
    assert not [c for c in nb.cells if c.cell_type == "code"]
    assert orgnb.writes(nb) == text


def test_comment_subtree_ends_at_same_level_headline():
    nb = orgnb.reads("* COMMENT a\n#+begin_src jupyter-python\n1\n#+end_src\n* b\n#+begin_src jupyter-python\n2\n#+end_src\n")
    assert [c.source for c in nb.cells if c.cell_type == "code"] == ["2"]


def test_eval_query_and_no_export_still_run():
    for v in ("query", "no-export", "never-export", "yes"):
        nb = orgnb.reads(f"#+begin_src jupyter-python :eval {v}\n1\n#+end_src\n")
        assert [c.cell_type for c in nb.cells] == ["code"], v


def test_unterminated_block_stays_prose():
    nb = orgnb.reads(CORPUS["unterminated"])
    assert all(c.cell_type == "markdown" for c in nb.cells)


# ---------------------------------------------------------------- edits ----
def test_edit_code_keeps_header_and_escapes():
    text = CORPUS["uppercase_and_args"]
    nb = orgnb.reads(text)
    nb.cells[0].source = "print(2)\n* oops"
    out = orgnb.writes(nb)
    assert "#+BEGIN_SRC jupyter-python :results output :exports both\nprint(2)\n,* oops\n#+END_SRC" in out
    assert out.startswith("#+NAME: foo\n#+HEADER: :session s\n")
    assert orgnb.reads(out).cells[0].source == "print(2)\n* oops"


def test_new_outputs_replace_results_and_unchanged_outputs_do_not():
    text = CORPUS["results_hash"]
    nb = orgnb.reads(text)
    nb.cells[0].outputs = [nbformat.v4.new_output("stream", name="stdout", text="1\n")]
    assert orgnb.writes(nb) == text  # same output => original bytes kept
    nb.cells[0].outputs = [nbformat.v4.new_output("execute_result", data={"text/plain": "42"}, execution_count=3)]
    assert orgnb.writes(nb).endswith("#+RESULTS[abc123]:\n: 42\n")


def test_clearing_outputs_removes_results():
    nb = orgnb.reads(CORPUS["results_hash"])
    nb.cells[0].outputs = []
    assert "#+RESULTS" not in orgnb.writes(nb)


def test_new_cells_from_jupyter():
    nb = orgnb.reads("* Title\n")
    nb.cells.append(nbformat.v4.new_markdown_cell("Some prose"))
    c = nbformat.v4.new_code_cell("print('hi')")
    c.outputs = [nbformat.v4.new_output("stream", name="stdout", text="hi\n"),
                 nbformat.v4.new_output("error", ename="E", evalue="v", traceback=["\x1b[31mTrace\x1b[0m"])]
    nb.cells.append(c)
    out = orgnb.writes(nb)
    assert out == ("* Title\n\nSome prose\n\n#+begin_src jupyter-python\nprint('hi')\n#+end_src\n\n"
                   "#+RESULTS:\n:results:\n: hi\n: Trace\n:end:\n")
    again = orgnb.reads(out)
    # Known limitation: Org has no cell boundaries, prose cells under one
    # headline merge on reload. Text is preserved, the split is not.
    assert [c.cell_type for c in again.cells] == ["markdown", "code"]
    assert again.cells[0].source == "* Title\n\nSome prose"


def test_image_outputs_go_to_files(tmp_path):
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    attach = orgnb.make_attacher(tmp_path, tmp_path)
    load = orgnb.make_loader(tmp_path, tmp_path)
    nb = orgnb.reads("#+begin_src jupyter-python\nplot()\n#+end_src\n")
    nb.cells[0].outputs = [nbformat.v4.new_output(
        "display_data", data={"image/png": base64.b64encode(png).decode(), "text/plain": "<Figure>"})]
    out = orgnb.writes(nb, attach=attach, load=load)
    link = out.split("[[file:")[1].split("]]")[0]
    assert (tmp_path / link).read_bytes() == png
    nb2 = orgnb.reads(out, load=load)
    assert base64.b64decode(nb2.cells[0].outputs[0]["data"]["image/png"]) == png
    assert orgnb.writes(nb2, attach=attach, load=load) == out


# ------------------------------------------------------------ security ----
def test_image_links_cannot_escape_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"\x89PNG secret")
    load = orgnb.make_loader(root, root)
    for target in ("../secret.png", str(secret), "~/../../" + str(secret)):
        assert load(target) is None
    text = f"#+begin_src jupyter-python\nx\n#+end_src\n\n#+RESULTS:\n[[file:{secret}]]\n"
    nb = orgnb.reads(text, load=load)
    assert "image/png" not in nb.cells[0].outputs[0]["data"]


def test_symlinked_output_dir_outside_root_is_refused(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir(); outside.mkdir()
    (root / ".ob-jupyter").symlink_to(outside)
    attach = orgnb.make_attacher(root, root)
    with pytest.raises(PermissionError):
        attach(b"x", "png")


# ------------------------------------------- agreement with real Emacs ----
def runs_unchanged(b):
    """Org evaluates the block, and runs exactly the written body."""
    return (b["runs"] and not b["var"] and not b["prologue"]
            and not (b["noweb"] and orgnb.NOWEB_REF.search(b["value"])))


@pytest.mark.parametrize("name", sorted(CORPUS))
def test_code_cells_match_what_org_itself_parses(name, org_oracle):
    text = CORPUS[name].lstrip("\ufeff").replace("\r\n", "\n")
    nb = orgnb.reads(text)
    primary = nb.metadata.org.primary_lang
    ours = [c.source.rstrip("\n") for c in nb.cells if c.cell_type == "code"]
    theirs = [b["value"] for b in org_oracle(text)  # oracle trims too
              if b["lang"] == primary and runs_unchanged(b)]
    assert ours == theirs


def test_edited_code_is_read_back_identically_by_org(org_oracle):
    nasty = "*args, = f()\n#+end_src\n  * x\n,* y\n#+RESULTS:\n\tz"
    nb = orgnb.reads("#+begin_src jupyter-python\nx\n#+end_src\n")
    nb.cells[0].source = nasty
    assert [b["value"] for b in org_oracle(orgnb.writes(nb)) if b["runs"]] == [nasty]


def test_blank_new_code_cell_is_not_written_but_existing_empty_block_is():
    nb = orgnb.reads("#+begin_src jupyter-python\n#+end_src\n")
    nb.cells.append(nbformat.v4.new_code_cell(""))
    assert orgnb.writes(nb) == "#+begin_src jupyter-python\n#+end_src\n"


def test_kernel_precedence_follows_org_babel():
    head = ("#+PROPERTY: header-args :session py :kernel generic\n"
            "#+PROPERTY: header-args:jupyter-python :kernel langspecific\n")
    block = "#+begin_src jupyter-python\n1\n#+end_src\n"
    assert orgnb.reads(head + block).metadata.kernelspec.name == "langspecific"
    own = "#+begin_src jupyter-python :kernel own\n1\n#+end_src\n"
    assert orgnb.reads(head + own).metadata.kernelspec.name == "own"
    assert orgnb.reads(head.splitlines()[0] + "\n" + block).metadata.kernelspec.name == "generic"
    other = "#+PROPERTY: header-args:R :kernel ir\n" + block
    assert orgnb.reads(other).metadata.kernelspec.name == "python3"


def test_markdown_block_becomes_markdown_cell_without_delimiters():
    nb = orgnb.reads(CORPUS["markdown_block"])
    md = nb.cells[1]
    assert md.cell_type == "markdown" and md.metadata.org.kind == "markdown-src"
    assert md.source == "# Title\n* not a headline\n**bold** and `code`\n\n```sh\nls\n```\n"
    assert "#+begin_src" not in md.source and "#+end_src" not in md.source
    # edit in Jupyter: markdown bullets that look like Org headlines get escaped
    md.source = "* bullet\n#+not a keyword"
    out = orgnb.writes(nb)
    assert "#+begin_src markdown\n,* bullet\n,#+not a keyword\n#+end_src" in out
    assert orgnb.reads(out).cells[1].source == "* bullet\n#+not a keyword"


def test_markdown_block_with_results_stays_org_text():
    nb = orgnb.reads(CORPUS["markdown_block_with_results"])
    assert [c.cell_type for c in nb.cells] == ["markdown"]
    assert "org" not in nb.cells[0].metadata or nb.cells[0].metadata.org.get("kind") != "markdown-src"


# ------------- what runs: org-element blocks, ob-core header arguments ----
# Each case: Org text, and the bodies that must become code cells. Every case
# is also checked against real Emacs (test_semantics_agree_with_org).
B = "#+begin_src jupyter-python\n{}\n#+end_src\n"
SEMANTICS = {
    # Issue 1: only blocks org-element parses are blocks.
    "in_example": ("#+begin_example\n" + B.format("bad") + "#+end_example\n", []),
    "in_export": ("#+begin_export html\n" + B.format("bad") + "#+end_export\n", []),
    "in_comment_block": ("#+begin_comment\n" + B.format("bad") + "#+end_comment\n", []),
    "in_verse": ("#+begin_verse\n" + B.format("bad") + "#+end_verse\n", []),
    "in_src_org": ("#+begin_src org\n#+begin_src jupyter-python\nbad\n#+end_src\n", []),
    "in_latex_env": ("\\begin{equation}\n" + B.format("bad") + "\\end{equation}\n", []),
    "broken_by_headline": ("#+begin_src jupyter-python\nbad\n* H\n#+end_src\n", []),
    "in_quote_runs": ("#+begin_quote\n" + B.format("ok") + "#+end_quote\n", ["ok"]),
    "in_drawer_runs": (":MYDRAWER:\n" + B.format("ok") + ":END:\n", ["ok"]),
    "after_example": ("#+begin_example\nx\n#+end_example\n" + B.format("ok"), ["ok"]),
    # Issue 2: :eval no from every source Babel reads.
    "preserve_indentation_switch": ("#+begin_src jupyter-python -i\n  x = 1\n#+end_src\n", ["  x = 1"]),
    "preserve_indentation_in_list": ("- item\n  #+begin_src jupyter-python -n -i :session s\n    x = 1\n  #+end_src\n", ["    x = 1"]),
    "eval_upper_case_runs": ("#+begin_src jupyter-python :eval NO\nok\n#+end_src\n", ["ok"]),
    "header_kw_eval_no": ("#+header: :eval no\n" + B.format("bad"), []),
    "header_kw_overrides_begin": ("#+header: :eval yes\n#+begin_src jupyter-python :eval no\nok\n#+end_src\n", ["ok"]),
    "file_plus_eval_no": ("#+PROPERTY: header-args :session s\n#+PROPERTY: header-args+ :eval no\n" + B.format("bad"), []),
    "subtree_eval_no": ("* A\n:PROPERTIES:\n:header-args: :eval no\n:END:\n" + B.format("bad")
                        + "* B\n" + B.format("ok"), ["ok"]),
    "subtree_inherited": ("* A\n:PROPERTIES:\n:header-args: :eval no\n:END:\n** A1\n" + B.format("bad"), []),
    "subtree_lang_specific": ("* A\n:PROPERTIES:\n:header-args:jupyter-python: :eval no\n:END:\n" + B.format("bad"), []),
    "subtree_plus": ("* A\n:PROPERTIES:\n:header-args: :session s\n:header-args+: :eval no\n:END:\n" + B.format("bad"), []),
    "subtree_after_planning": ("* A\nSCHEDULED: <2026-12-21 Mon>\n:PROPERTIES:\n:header-args: :eval no\n:END:\n" + B.format("bad"), []),
    "child_overrides": ("* A\n:PROPERTIES:\n:header-args: :eval no\n:END:\n** A1\n:PROPERTIES:\n:header-args: :eval yes\n:END:\n" + B.format("ok"), ["ok"]),
    "top_drawer": (":PROPERTIES:\n:header-args: :eval no\n:END:\n" + B.format("bad"), []),
    # Issue 2b: only jupyter-* languages run in a kernel.
    "plain_python": ("#+begin_src python\nbad\n#+end_src\n" + B.format("ok"), ["ok"]),
    # Issues 3 and 4: Babel would run a different body.
    "var": ("#+begin_src jupyter-python :var x=1\nbad\n#+end_src\n", []),
    "var_from_property": ("#+PROPERTY: header-args :var x=1\n" + B.format("bad"), []),
    "prologue": ("#+begin_src jupyter-python :prologue import os\nbad\n#+end_src\n", []),
    "noweb_ref": ("#+begin_src jupyter-python :noweb yes\n<<helper>>\nbad\n#+end_src\n", []),
    "noweb_no_ref": ("#+begin_src jupyter-python :noweb yes\nok\n#+end_src\n", ["ok"]),
    "noweb_tangle_only": ("#+begin_src jupyter-python :noweb tangle\n<<h>>\nok\n#+end_src\n", ["<<h>>\nok"]),
    "noweb_off": ("#+begin_src jupyter-python\nx = a <<b>> c\n#+end_src\n", ["x = a <<b>> c"]),
}


@pytest.mark.parametrize("name", sorted(SEMANTICS))
def test_what_becomes_a_code_cell(name):
    text, expected = SEMANTICS[name]
    nb = orgnb.reads(text)
    assert [c.source for c in nb.cells if c.cell_type == "code"] == expected
    assert orgnb.writes(nb) == text


@pytest.mark.parametrize("name", sorted(SEMANTICS))
def test_semantics_agree_with_org(name, org_oracle):
    text, expected = SEMANTICS[name]
    theirs = [b["value"] for b in org_oracle(text)
              if b["lang"] == "jupyter-python" and runs_unchanged(b)]
    assert theirs == expected


def test_kernel_comes_from_the_resolved_header_arguments():
    text = ("#+PROPERTY: header-args:jupyter-python :kernel filelevel\n"
            "* A\n:PROPERTIES:\n:header-args:jupyter-python+: :session s\n:END:\n" + B.format("1"))
    assert orgnb.reads(text).metadata.kernelspec.name == "filelevel"
    text = "#+header: :kernel hdr\n#+begin_src jupyter-python :kernel own\n1\n#+end_src\n"
    assert orgnb.reads(text).metadata.kernelspec.name == "hdr"   # #+header: comes after the begin line


@pytest.mark.parametrize("args, expected", [
    (":eval no :kernel k", [(":eval", "no"), (":kernel", "k")]),
    (':var s="a :b" :eval no', [(":var", 's="a :b"'), (":eval", "no")]),
    (":var x=(f :y) :session s", [(":var", "x=(f :y)"), (":session", "s")]),
    (":var a=1 b=2", [(":var", "a=1 b=2")]),
    (":results", [(":results", None)]),
])
def test_parse_header_arguments(args, expected):
    assert orgnb.parse_header_arguments(args) == expected


# ------------------------------- outputs, as emacs-jupyter writes them ----
def _save(outputs, tmp_path):
    nb = orgnb.reads(B.format("x"))
    nb.cells[0].outputs = [nbformat.v4.new_output("display_data", data=d) for d in outputs]
    return orgnb.writes(nb, attach=orgnb.make_attacher(tmp_path, tmp_path))


def test_output_priority_follows_emacs_jupyter(tmp_path):
    png = base64.b64encode(b"\x89PNG").decode()
    out = _save([{"image/png": png, "image/svg+xml": "<svg/>", "text/plain": "fig"}], tmp_path)
    assert out.endswith(".svg]]\n")                       # svg before png
    out = _save([{"text/org": "| a | b |", "text/html": "<b>x</b>", "text/plain": "t"}], tmp_path)
    assert out.endswith("#+RESULTS:\n| a | b |\n")       # text/org first; a table stays bare
    out = _save([{"text/org": "Some *bold* text", "text/plain": "t"}], tmp_path)
    assert out.endswith("#+RESULTS:\n:results:\nSome *bold* text\n:end:\n")  # other raw Org: drawer


def test_types_org_cannot_store_are_not_stored(tmp_path):
    out = _save([{"application/vnd.plotly.v1+json": {"data": []}}], tmp_path)
    assert "#+RESULTS:" not in out                         # as emacs-jupyter: nothing
    out = _save([{"application/vnd.jupyter.widget-view+json": {"model_id": "a"},
                  "text/plain": "IntSlider(value=5)"}], tmp_path)
    assert out.endswith("#+RESULTS:\n: IntSlider(value=5)\n")


def test_org_results_read_back_as_text_org(tmp_path):
    text = B.format("x") + "\n#+RESULTS:\n:results:\nSome *bold* text\n:end:\n"
    (out,) = orgnb.reads(text).cells[0].outputs
    assert out.data["text/org"] == "Some *bold* text"
    assert orgnb.writes(orgnb.reads(text)) == text


# ---------------------------------- :results handling and :file, as Babel ----
RESULTS_CASES = {
    "default": ("#+begin_src jupyter-python\n1\n#+end_src\n", "replace", None),
    "silent": ("#+begin_src jupyter-python :results silent\n1\n#+end_src\n", "silent", None),
    "file_level_output_block_append": (
        "#+PROPERTY: header-args :results output\n#+begin_src jupyter-python :results append\n1\n#+end_src\n",
        "append", None),
    "block_overrides_same_group": (
        "#+PROPERTY: header-args :results append\n#+begin_src jupyter-python :results prepend\n1\n#+end_src\n",
        "prepend", None),
    "file": ("#+begin_src jupyter-python :file plot.png\n1\n#+end_src\n", "replace", "plot.png"),
    "file_output_dir": ("#+begin_src jupyter-python :output-dir figs :file plot.png\n1\n#+end_src\n",
                        "replace", "figs/plot.png"),
    "file_ext_name": ("#+name: chart\n#+begin_src jupyter-python :file-ext svg\n1\n#+end_src\n",
                      "replace", "chart.svg"),
}


@pytest.mark.parametrize("name", sorted(RESULTS_CASES))
def test_results_params_agree_with_org(name, org_oracle, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # org-babel-generate-file-param creates :output-dir
    text, handling, file = RESULTS_CASES[name]
    (b,) = org_oracle(text)
    assert handling in b["results"].split() and b["file"] == file
    (cell,) = [c for c in orgnb.reads(text).cells if c.cell_type == "code"]
    org = cell.metadata.org
    assert org.get("results_handling", "replace") == handling and org.get("file") == file


def _rerun(text, outputs, **kw):
    nb = orgnb.reads(text)
    nb.cells[0].outputs = outputs
    return orgnb.writes(nb, **kw)


def test_results_silent_keeps_what_the_file_had():
    text = "#+begin_src jupyter-python :results silent\n1\n#+end_src\n\n#+RESULTS:\n: old\n"
    assert _rerun(text, [nbformat.v4.new_output("stream", name="stdout", text="new\n")]) == text
    bare = "#+begin_src jupyter-python :results silent\n1\n#+end_src\n"
    assert _rerun(bare, [nbformat.v4.new_output("stream", name="stdout", text="new\n")]) == bare


def test_results_append_and_prepend():
    new = [nbformat.v4.new_output("stream", name="stdout", text="new\n")]
    text = "#+begin_src jupyter-python :results append\n1\n#+end_src\n\n#+RESULTS:\n: old\n"
    assert _rerun(text, new).endswith("#+RESULTS:\n: old\n: new\n")
    text = text.replace("append", "prepend")
    assert _rerun(text, new).endswith("#+RESULTS:\n: new\n: old\n")


def test_file_param_names_the_image(tmp_path):
    png = base64.b64encode(b"\x89PNG data").decode()
    text = "#+begin_src jupyter-python :output-dir figs :file plot.png\n1\n#+end_src\n"
    out = _rerun(text, [nbformat.v4.new_output("display_data", data={"image/png": png})],
                 attach=orgnb.make_attacher(tmp_path, tmp_path))
    assert out.endswith("#+RESULTS:\n[[file:figs/plot.png]]\n")
    assert (tmp_path / "figs" / "plot.png").read_bytes() == b"\x89PNG data"


def test_file_param_cannot_escape_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    text = "#+begin_src jupyter-python :file ../../evil.png\n1\n#+end_src\n"
    png = base64.b64encode(b"\x89PNG").decode()
    with pytest.raises(PermissionError):
        _rerun(text, [nbformat.v4.new_output("display_data", data={"image/png": png})],
               attach=orgnb.make_attacher(root, root))


# -------------------------------------------- cells created in Jupyter ----
def test_split_cell_does_not_duplicate_name_or_results():
    text = ("#+name: calc\n#+begin_src jupyter-python :session s\na = 1\nb = 2\n#+end_src\n\n"
            "#+RESULTS: calc\n: 2\n")
    nb = orgnb.reads(text)
    second = copy.deepcopy(nb.cells[0])          # what JupyterLab's split does
    nb.cells[0].source, second.source = "a = 1", "b = 2"
    nb.cells[0].outputs, second.outputs = [], []
    nb.cells.insert(1, second)
    out = orgnb.writes(nb)
    assert out.count("#+name: calc") == 1 and "#+RESULTS: calc\n: 2" not in out
    assert "#+begin_src jupyter-python :session s\nb = 2\n#+end_src" in out
    assert orgnb.writes(orgnb.reads(out)) == out


def test_new_cell_gets_the_neighbours_own_session_arguments():
    text = "#+begin_src jupyter-python :session py :kernel python3 :results output\n1\n#+end_src\n"
    nb = orgnb.reads(text)
    nb.cells.append(nbformat.v4.new_code_cell("2"))
    assert orgnb.writes(nb).endswith(
        "#+begin_src jupyter-python :session py :kernel python3\n2\n#+end_src\n")


def test_new_cell_relies_on_inherited_arguments_when_the_file_sets_them():
    text = "#+PROPERTY: header-args:jupyter-python :session py\n\n#+begin_src jupyter-python\n1\n#+end_src\n"
    nb = orgnb.reads(text)
    nb.cells.append(nbformat.v4.new_code_cell("2"))
    assert orgnb.writes(nb).endswith("#+begin_src jupyter-python\n2\n#+end_src\n")
    nb.cells.append(nbformat.v4.new_code_cell(""))        # an empty new cell is still not written
    assert orgnb.writes(nb).endswith("#+begin_src jupyter-python\n2\n#+end_src\n")


# ---------------------- what the notebook view shows about header arguments ----
def test_inherited_arguments_and_reasons_are_reported():
    text = ("#+PROPERTY: header-args:jupyter-python :session s\n"
            "* A\n:PROPERTIES:\n:header-args: :eval no\n:END:\n"
            "#+begin_src jupyter-python :results output\nbad\n#+end_src\n"
            "* B\n#+begin_src jupyter-python\nok\n#+end_src\n"
            "#+begin_src jupyter-python :var x=1\nv\n#+end_src\n"
            "#+begin_src sh\nls\n#+end_src\n"
            "#+begin_src\nplain listing\n#+end_src\n"
            "* COMMENT C\n#+begin_src jupyter-python\nc\n#+end_src\n")
    nb = orgnb.reads(text)
    assert orgnb.writes(nb) == text
    listings = [l for c in nb.cells for l in c.metadata.org.get("listings", [])]
    assert [(l["lang"], l["args"], l.get("inherited"), l.get("not_run")) for l in listings] == [
        ("jupyter-python", ":results output", ":eval no :session s", ":eval no"),
        ("jupyter-python", ":var x=1", ":session s", ":var: Babel runs a different body"),
        ("sh", "", None, "not a Jupyter language: Babel runs it outside a kernel"),
        ("", "", None, None),
        ("jupyter-python", "", ":session s", "under a COMMENT heading"),
    ]
    (code,) = [c for c in nb.cells if c.cell_type == "code"]
    assert code.metadata.org.inherited == ":session s"
