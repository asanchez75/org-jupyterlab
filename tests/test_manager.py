"""The contents-manager layer, exercised the way jupyter_server calls it."""

import asyncio
import json

import nbformat
import pytest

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
    return request.param(root_dir=str(tmp_path))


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
