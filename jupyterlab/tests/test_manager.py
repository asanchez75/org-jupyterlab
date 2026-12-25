"""The contents-manager layer, exercised the way jupyter_server calls it."""

import asyncio
import json
import logging
import types

import nbformat
import pytest
from nbformat.sign import MemorySignatureStore, NotebookNotary
from tornado.web import HTTPError

from jupyter_org import OrgContentsManager, SyncOrgContentsManager

ORG = """#+TITLE: t
#+PROPERTY: header-args:jupyter-python :session py :kernel python3

* Section
#+begin_src jupyter-python
print("hi")
#+end_src

#+RESULTS:
: hi
"""


def run(x):
    return asyncio.run(x) if asyncio.iscoroutine(x) else x


@pytest.fixture(params=[OrgContentsManager, SyncOrgContentsManager])
def cm(request, tmp_path):
    (tmp_path / "doc.org").write_text(ORG)
    (tmp_path / "plain.txt").write_text("x")
    nbformat.write(nbformat.v4.new_notebook(), tmp_path / "real.ipynb")
    m = request.param(root_dir=str(tmp_path))
    # A throwaway signature database and key: never the user's.
    m.notary = NotebookNotary(secret=b"test key", store_factory=MemorySignatureStore)
    return m


def test_org_is_served_as_notebook(cm):
    model = run(cm.get("doc.org"))
    assert model["type"] == "notebook" and model["format"] == "json"
    nb = model["content"]
    assert [c.cell_type for c in nb.cells] == ["markdown", "markdown", "code"]
    assert nb.metadata.kernelspec.name == "python3"


def test_text_editor_still_gets_raw_text(cm):
    model = run(cm.get("doc.org", type="file", format="text"))
    assert model["content"] == ORG


def test_listing_marks_org_as_notebook_and_leaves_others(cm):
    listing = {m["name"]: m["type"] for m in run(cm.get(""))["content"]}
    assert listing == {"doc.org": "notebook", "plain.txt": "file", "real.ipynb": "notebook"}


def test_save_untouched_notebook_is_byte_identical(cm, tmp_path):
    model = run(cm.get("doc.org"))
    # simulate the browser: JSON round trip, then PUT
    content = json.loads(json.dumps(model["content"]))
    run(cm.save({"type": "notebook", "content": content}, "doc.org"))
    assert (tmp_path / "doc.org").read_text() == ORG
    assert not list(tmp_path.glob("*.ipynb*")) or [p.name for p in tmp_path.glob("*.ipynb")] == ["real.ipynb"]


def test_save_after_running_a_cell(cm, tmp_path):
    nb = run(cm.get("doc.org"))["content"]
    nb.cells[2].source = 'print("bye")'
    nb.cells[2].outputs = [nbformat.v4.new_output("stream", name="stdout", text="bye\n")]
    run(cm.save({"type": "notebook", "content": nb}, "doc.org"))
    text = (tmp_path / "doc.org").read_text()
    assert text == ORG.replace('print("hi")', 'print("bye")').replace(": hi", ": bye")


def test_ipynb_untouched(cm):
    assert run(cm.get("real.ipynb"))["type"] == "notebook"


def test_checkpoints_hold_org_text(cm, tmp_path):
    run(cm.create_checkpoint("doc.org"))
    (tmp_path / "doc.org").write_text("* changed\n")
    run(cm.restore_checkpoint("checkpoint", "doc.org"))
    assert (tmp_path / "doc.org").read_text() == ORG


def test_copy_is_byte_identical(cm, tmp_path):
    run(cm.copy("doc.org", ""))
    copies = [p for p in tmp_path.glob("*.org") if p.name != "doc.org"]
    assert len(copies) == 1 and copies[0].read_text() == ORG


def test_new_untitled_org_notebook(cm, tmp_path):
    # jupyter_server forces .ipynb for type="notebook"; a new Org notebook is
    # created as an empty file, then opened as a notebook.
    model = run(cm.new_untitled(type="file", ext=".org"))
    nb = run(cm.get(model["path"]))["content"]
    nb.cells.append(nbformat.v4.new_code_cell("1 + 1"))
    run(cm.save({"type": "notebook", "content": nb}, model["path"]))
    assert (tmp_path / model["name"]).read_text() == "#+begin_src jupyter-python\n1 + 1\n#+end_src\n"


def test_hash_is_of_the_org_bytes(cm, tmp_path):
    import hashlib
    model = run(cm.get("doc.org", require_hash=True))
    assert model["hash"] == hashlib.sha256((tmp_path / "doc.org").read_bytes()).hexdigest()


# --------------------------------------------------------------------------
# Trust: an Org file is signed on its bytes and those of the files it links to
# --------------------------------------------------------------------------
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"/>'
RICH = """#+begin_src jupyter-python
1
#+end_src

#+RESULTS:
[[file:pic.svg]]

#+begin_src jupyter-python
2
#+end_src

#+RESULTS:
| a | b |
"""


@pytest.fixture
def rich(cm, tmp_path):
    (tmp_path / "pic.svg").write_bytes(SVG)
    (tmp_path / "rich.org").write_text(RICH)
    return cm


def trusted(cm, path):
    cells = [c for c in run(cm.get(path))["content"].cells if c.cell_type == "code"]
    flags = {c.metadata.get("trusted") for c in cells}
    assert len(flags) == 1, flags  # all marked, the same way
    return flags.pop()


def save_as_trusted(cm, path):
    """What the browser saves after "Trust Notebook": JSON, cells trusted."""
    nb = json.loads(json.dumps(run(cm.get(path))["content"]))
    for c in nb["cells"]:
        if c["cell_type"] == "code":
            c["metadata"]["trusted"] = True
    run(cm.save({"type": "notebook", "content": nb}, path))


def test_rich_org_file_starts_untrusted(rich):
    assert trusted(rich, "rich.org") is False


def test_saving_untrusted_does_not_sign(rich):
    nb = json.loads(json.dumps(run(rich.get("rich.org"))["content"]))
    run(rich.save({"type": "notebook", "content": nb}, "rich.org"))
    assert trusted(rich, "rich.org") is False


def test_trust_survives_the_round_trip(rich, tmp_path):
    save_as_trusted(rich, "rich.org")
    assert (tmp_path / "rich.org").read_text() == RICH  # nothing else written
    assert trusted(rich, "rich.org") is True
    assert trusted(rich, "rich.org") is True  # cell ids differ on each read


def test_editing_the_org_text_drops_trust(rich, tmp_path):
    save_as_trusted(rich, "rich.org")
    (tmp_path / "rich.org").write_text(RICH.replace("| a | b |", "| a | c |"))
    assert trusted(rich, "rich.org") is False


def test_changing_a_linked_file_drops_trust(rich, tmp_path):
    save_as_trusted(rich, "rich.org")
    (tmp_path / "pic.svg").write_bytes(SVG.replace(b'"4"', b'"5"'))
    assert trusted(rich, "rich.org") is False


def test_creating_a_missing_linked_file_drops_trust(rich, tmp_path):
    (tmp_path / "pic.svg").unlink()
    save_as_trusted(rich, "rich.org")
    assert trusted(rich, "rich.org") is True
    (tmp_path / "pic.svg").write_bytes(SVG)
    assert trusted(rich, "rich.org") is False


def test_output_written_on_save_is_covered(rich, tmp_path):
    nb = json.loads(json.dumps(run(rich.get("rich.org"))["content"]))
    code = [c for c in nb["cells"] if c["cell_type"] == "code"]
    code[1]["outputs"] = [nbformat.v4.new_output(
        "display_data", data={"image/svg+xml": SVG.decode()})]
    for c in code:
        c["metadata"]["trusted"] = True
    run(rich.save({"type": "notebook", "content": nb}, "rich.org"))
    assert trusted(rich, "rich.org") is True
    [written] = (tmp_path / ".ob-jupyter").iterdir()
    written.write_bytes(b"<svg/>")  # same content-addressed name
    assert trusted(rich, "rich.org") is False


def test_trust_notebook_signs_the_file_on_disk(rich):
    run(rich.trust_notebook("rich.org"))
    assert trusted(rich, "rich.org") is True


def test_plain_output_notebook_is_signed_on_save(cm):
    # As for .ipynb: no rich output, nothing to distrust.
    nb = json.loads(json.dumps(run(cm.get("doc.org"))["content"]))
    run(cm.save({"type": "notebook", "content": nb}, "doc.org"))
    assert trusted(cm, "doc.org") is True


def test_org_digest_cannot_collide_with_a_notebook_digest(rich):
    # Same key and database as nbformat's notebook signatures.
    nb = nbformat.v4.new_notebook()
    stream = b"".join(__import__("nbformat.sign", fromlist=["x"]).yield_everything(nb))
    assert stream[:1] != b"\0"  # Org digests start with a length prefix


def test_ipynb_trust_unchanged(cm):
    nb = nbformat.v4.new_notebook(cells=[nbformat.v4.new_code_cell(
        "x", outputs=[nbformat.v4.new_output("display_data", data={"text/html": "<b>x</b>"})])])
    run(cm.save({"type": "notebook", "content": nb}, "real.ipynb"))
    assert trusted(cm, "real.ipynb") is False
    run(cm.trust_notebook("real.ipynb"))
    assert trusted(cm, "real.ipynb") is True


def files_path(cm, tmp_path, path):
    """The file /files/PATH serves; HTTPError if it is refused."""
    f = tmp_path / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x")
    cls = cm.files_handler_class
    handler = cls.__new__(cls)
    handler.application = types.SimpleNamespace(
        settings={"contents_manager": cm, "serverapp": None})
    handler.request = types.SimpleNamespace(path=f"/files/{path}")
    handler.path = path
    handler.default_filename = None
    handler._log = logging.getLogger("t")
    return handler.validate_absolute_path(str(tmp_path), str(f))


@pytest.mark.parametrize("path", [
    ".ob-jupyter/a.png", "sub/.ob-jupyter/a.svg", "plain.txt"])
def test_images_of_the_output_dir_are_served(cm, tmp_path, path):
    assert files_path(cm, tmp_path, path) == str(tmp_path / path)


@pytest.mark.parametrize("path", [
    ".env", ".secret/a.png", ".ob-jupyter/a.txt", ".ob-jupyter/.a.png",
    ".secret/.ob-jupyter/a.png", ".ob-jupyter/deep/a.png"])
def test_other_hidden_files_are_not_served(cm, tmp_path, path):
    with pytest.raises(HTTPError) as e:
        files_path(cm, tmp_path, path)
    assert e.value.status_code == 404
