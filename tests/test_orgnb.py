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
    "crlf": "* A\r\n\r\n#+begin_src python\r\nx = 1\r\n#+end_src\r\n",
    "bom": "\ufeff#+TITLE: t\n",
    "leading_and_trailing_blanks": "\n\n* A\n\n\n",
    "adjacent_blocks": "#+begin_src python\na\n#+end_src\n#+begin_src python\nb\n#+end_src\n",
    "uppercase_and_args": "#+NAME: foo\n#+HEADER: :var x=1\n#+BEGIN_SRC python :results output :exports both\nprint(1)\n#+END_SRC\n\n#+RESULTS: foo\n: 1\n",
    "escaped_lines": "#+begin_src python\n,* not a headline\n,#+end_src\n  ,*args, = f()\n,,*x\n#+end_src\n",
    "indented_in_list": "- item\n  #+begin_src python\n    if x:\n        y()\n  #+end_src\n",
    "unterminated": "#+begin_src python\nx = 1\n* Heading\n",
    "foreign_language": "#+begin_src sh\nls\n#+end_src\n\n#+RESULTS:\n: a\n\n#+begin_src python\n1\n#+end_src\n",
    "results_drawer": "#+begin_src jupyter-python\nprint(1); 2\n#+end_src\n\n#+RESULTS:\n:results:\n: 1\n: 2\n:end:\n",
    "results_example": "#+begin_src python\nx\n#+end_src\n\n#+RESULTS:\n#+begin_example\na\n,* b\n#+end_example\n",
    "results_table": "#+begin_src python\nx\n#+end_src\n\n#+RESULTS:\n| a | b |\n|---+---|\n| 1 | 2 |\n\ntext\n",
    "empty_results": "#+begin_src python\nx\n#+end_src\n\n#+RESULTS:\n\n* Next\n",
    "results_hash": "#+begin_src python :cache yes\nx\n#+end_src\n\n#+RESULTS[abc123]:\n: 1\n",
    "src_without_lang": "#+begin_src\nfoo\n#+end_src\n",
    "whitespace_only_lines": "text \n   \n\t\n#+begin_src python\nx\n   \ny\n#+end_src\n",
    "example_containing_src": "#+begin_example\n,#+begin_src python\nx\n,#+end_src\n#+end_example\n",
    "headline_like_text": "*bold* at start\n* Real headline\n** Sub\nbody\n",
    "affiliated_only_before_block": "* H\n#+name: a\n#+begin_src python\n1\n#+end_src\n",
    "markdown_block": "* Q\n#+begin_src markdown\n# Title\n,* not a headline\n**bold** and `code`\n\n```sh\nls\n```\n\n#+end_src\n\ntext\n",
    "markdown_block_indented_named": "- x\n  #+NAME: md\n  #+begin_src md\n    - item\n  #+end_src\n",
    "markdown_block_with_results": "#+begin_src markdown\nx\n#+end_src\n\n#+RESULTS:\n: x\n",
    "code_block_trailing_blank": "#+begin_src python\nx = 1\n\n#+end_src\n",
    "unicode": "* Ünïcödé 🎉\n#+begin_src python\nprint('é')\n#+end_src\n",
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
    "#+begin_src python :eval no\nrm_everything()\n#+end_src\n",
    "#+begin_src python :eval never\nrm_everything()\n#+end_src\n",
    "#+PROPERTY: header-args:python :eval never\n#+begin_src python\nrm_everything()\n#+end_src\n",
    "* COMMENT Old stuff\n#+begin_src python\nrm_everything()\n#+end_src\n",
    "* TODO [#A] COMMENT Old stuff\n** Child\n#+begin_src python\nrm_everything()\n#+end_src\n",
    "#+begin_src\nno language\n#+end_src\n",
])
def test_blocks_org_babel_never_runs_are_not_code_cells(text):
    nb = orgnb.reads(text)
    assert not [c for c in nb.cells if c.cell_type == "code"]
    assert orgnb.writes(nb) == text


def test_comment_subtree_ends_at_same_level_headline():
    nb = orgnb.reads("* COMMENT a\n#+begin_src python\n1\n#+end_src\n* b\n#+begin_src python\n2\n#+end_src\n")
    assert [c.source for c in nb.cells if c.cell_type == "code"] == ["2"]


def test_eval_query_and_no_export_still_run():
    for v in ("query", "no-export", "never-export", "yes"):
        nb = orgnb.reads(f"#+begin_src python :eval {v}\n1\n#+end_src\n")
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
    assert "#+BEGIN_SRC python :results output :exports both\nprint(2)\n,* oops\n#+END_SRC" in out
    assert out.startswith("#+NAME: foo\n#+HEADER: :var x=1\n")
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
    nb = orgnb.reads("#+begin_src python\nplot()\n#+end_src\n")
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
    text = f"#+begin_src python\nx\n#+end_src\n\n#+RESULTS:\n[[file:{secret}]]\n"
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
@pytest.mark.parametrize("name", sorted(CORPUS))
def test_code_cells_match_what_org_itself_parses(name, org_oracle):
    text = CORPUS[name].lstrip("\ufeff").replace("\r\n", "\n")
    nb = orgnb.reads(text)
    primary = nb.metadata.org.primary_lang
    ours = [c.source.rstrip("\n") for c in nb.cells if c.cell_type == "code"]
    theirs = [b["value"] for b in org_oracle(text)  # oracle trims too
              if b["lang"] == primary and b["runs"]]
    assert ours == theirs


def test_edited_code_is_read_back_identically_by_org(org_oracle):
    nasty = "*args, = f()\n#+end_src\n  * x\n,* y\n#+RESULTS:\n\tz"
    nb = orgnb.reads("#+begin_src python\nx\n#+end_src\n")
    nb.cells[0].source = nasty
    assert [b["value"] for b in org_oracle(orgnb.writes(nb)) if b["runs"]] == [nasty]


def test_blank_new_code_cell_is_not_written_but_existing_empty_block_is():
    nb = orgnb.reads("#+begin_src python\n#+end_src\n")
    nb.cells.append(nbformat.v4.new_code_cell(""))
    assert orgnb.writes(nb) == "#+begin_src python\n#+end_src\n"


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
