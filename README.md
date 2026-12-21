# jupyter-org

A Jupyter server and JupyterLab extension that opens Org-mode files as
notebooks. The `.org` file is the only file: there is no `.ipynb` and no sync
step. The server parses Org when a notebook is opened and writes Org when it
is saved, so the same file can be edited in Emacs (emacs-jupyter) and in
JupyterLab or Notebook 7.

```
Emacs (emacs-jupyter) ──edits──▶  notes.org  ◀──opens/saves── JupyterLab
                                      │
                                      └── .ob-jupyter/<sha1>.png   (image outputs)
```

Its Emacs counterpart, [org-jupyterlab](#emacs-org-jupyterlab), installs and
runs JupyterLab from Emacs, and makes `C-c C-c` in Emacs and Shift+Enter in
the browser run in the same kernel.

## Installation

### Requirements

- JupyterLab 4.7 or later, or a Jupyter Notebook 7 built on it (earlier 4.x
  versions load the extension but log version warnings in the browser console)
- Node.js and npm, only to install from a clone (to build the browser extension)

### Choose a route

There are three ways to install. Pick one:

| Route | Needs Node.js | Use it to |
|---|---|---|
| [From a release](#from-a-release) | no | use the extension |
| [From a clone](#from-a-clone) | yes | use the latest code or your changes |
| [From a clone, without installing](#from-a-clone-without-installing) | yes | point an existing JupyterLab at the clone |

### From a release

Each [GitHub release](https://github.com/asanchez75/jupyter-org/releases) has a
wheel with the server extension and the browser extension, enabled on install:

```sh
pip install https://github.com/asanchez75/jupyter-org/releases/download/v0.1.4/jupyter_org-0.1.4-py3-none-any.whl
```

Nothing else is needed: go to [Check that it is active](#check-that-it-is-active).

### From a clone

In the commands below, `<repo>` is the path to your clone. Installing builds
the browser extension automatically (Node.js and npm must be on `PATH`), and
fails if it cannot. An installed package enables itself through
`etc/jupyter/jupyter_server_config.d/jupyter_org.json` and installs the
browser extension, so no flags are needed.

Into an existing environment (pip, conda, venv):

```sh
pip install <repo>
```

One-off, with uv (a cached throwaway environment):

```sh
uv run --no-project --with jupyterlab --with <repo> jupyter lab
uv run --no-project --with notebook   --with <repo> jupyter notebook
```

Add `--with <package>` for libraries your code needs, e.g. `--with matplotlib`.

As permanent commands, with uv tool:

```sh
uv tool install --with <repo> --with-executables-from notebook jupyterlab
```

This puts `jupyter-lab` and `jupyter-notebook` on `PATH`, but not `jupyter`.
After updating the clone, run the same command with `--force`.

### From a clone, without installing

First build the browser extension. It is not committed: build it once after
cloning, and again after changing the TypeScript. The build needs
`jupyter-builder` on `PATH` (it comes with JupyterLab 4.7, or
`pip install jupyter-builder`):

```sh
cd labextension && npm install && npm run build && cd ..
```

This writes `jupyter_org/labextensions/jupyter-org/`. Then point an existing
JupyterLab 4 or Notebook 7 at the clone:

```sh
REPO=/path/to/jupyter-org
PYTHONPATH="$REPO" jupyter lab \
  --ServerApp.jpserver_extensions="{'jupyter_org': True}" \
  --LabApp.extra_labextensions_path="$REPO/jupyter_org/labextensions"
```

| Setting                                 | Purpose                                                |
|-----------------------------------------|--------------------------------------------------------|
| `PYTHONPATH`                            | makes the `jupyter_org` package importable             |
| `--ServerApp.jpserver_extensions=...`   | enables the server extension (`.org` served as notebooks) |
| `--LabApp.extra_labextensions_path=...` | loads the browser extension (Org rendering, highlighting) |

- Give `extra_labextensions_path` as a bare path. A bracketed list such as
  `"['...']"` is read as one literal string and the extension silently does
  not load.
- The path is the `labextensions` directory that contains `jupyter-org/`, not
  `jupyter-org/` itself.
- For Notebook 7, use `jupyter notebook` and `--JupyterNotebookApp.` instead
  of `--LabApp.`.
- Kernels started by this server inherit `PYTHONPATH`.

As a shell function:

```sh
jorg() {
  local REPO=/path/to/jupyter-org
  PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}" jupyter lab \
    --ServerApp.jpserver_extensions="{'jupyter_org': True}" \
    --LabApp.extra_labextensions_path="$REPO/jupyter_org/labextensions" "$@"
}
```

### Check that it is active

The server log should contain:

```
jupyter_org | extension was successfully linked.
jupyter_org: serving .org files as notebooks (on AsyncLargeFileManager)
```

### Configuration (optional)

The extension works as installed. To change its defaults, set these options
in `jupyter_server_config.py` (the values shown are the defaults):

```python
c.OrgContentsManager.org_extensions = [".org"]
c.OrgContentsManager.org_output_dir = ".ob-jupyter"
c.OrgContentsManager.org_default_to_notebook = True
```

| Option                    | Meaning                                                  |
|---------------------------|----------------------------------------------------------|
| `org_extensions`          | file extensions handled as Org                           |
| `org_output_dir`          | directory where image outputs are written                |
| `org_default_to_notebook` | list Org files as notebooks (`False`: as plain files)    |

Servers that use the synchronous contents manager get `SyncOrgContentsManager`.

- Jupyter serves the directory it is started in. Use
  `--ServerApp.root_dir=DIR` to serve another one; files outside it cannot be
  opened.
- If another contents manager is configured (`c.ServerApp.contents_manager_class`),
  Org support is layered on top of it. It must be file-based; otherwise the
  extension logs a warning and stays off. Layering on Jupytext is untested.
- To disable the extension for one launch:
  `--ServerApp.jpserver_extensions="{'jupyter_org': False}"`.

## Org rendering in JupyterLab

### Using it

- Double-click an `.org` file to open it as a notebook. *Open With → Editor*
  shows the raw Org text.
- The kernel is the one named by `:kernel` in the file's header arguments. It
  must exist as a kernelspec (`jupyter kernelspec list`); otherwise JupyterLab
  falls back to `python3` or asks.
- JupyterLab does not reload a file changed on disk. After saving in Emacs,
  reload the notebook from disk (File menu) before editing it in the browser,
  or one side overwrites the other.
- JupyterLab does not display SVG outputs of untrusted notebooks, and runs
  no scripts in their HTML. An `.org` file with such results starts
  untrusted: run *Trust Notebook* from the command palette
  (`Ctrl+Shift+C`; see [Trust](#trust)).

### What becomes a cell

The mapping follows Org's own element model (Org manual: "Blocks",
"Literal Examples", "Structure of Code Blocks", "Comment Lines"; `org-element`):

| Org                                              | Notebook                                                                                           |
|--------------------------------------------------|----------------------------------------------------------------------------------------------------|
| `#+begin_src jupyter-<lang>` that Babel evaluates, unchanged | code cell (de-indented, comma-unescaped)                                                |
| `#+RESULTS:` after it                            | outputs (`: text`, `#+begin_example`, `[[file:x.png]]`, `#+begin_export html`, `:results:` drawer) |
| `#+begin_src markdown` (no `#+RESULTS:`)         | Markdown cell, body only, rendered as Markdown                                                     |
| everything else                                  | Org text in markdown cells (split at headlines), rendered as Org's HTML export does                |

"Everything else" covers the following:
- **Not a src block for Org:** text inside `example`, `export`, `comment`,
  `verse` or `src` blocks and LaTeX environments, and a "block" with an
  unescaped headline line before its `#+end_src`. Only blocks that
  `org-element` parses count.
- **Not evaluated by Babel:** `:eval no`/`never` and blocks under a `COMMENT`
  headline. Header arguments are resolved as `ob-core` does: inherited
  `header-args`/`header-args:<lang>` properties of the enclosing headings
  (with `+` accumulation), `#+PROPERTY:` lines (with `header-args+`), the
  begin line, then `#+header:` lines, later ones winning. `:eval` values
  are case-sensitive, as in Babel (`:eval NO` runs).
- **Run by Babel with a different body:** `:var`, `:prologue`/`:epilogue`,
  and noweb references that `:noweb` expands during evaluation. Jupyter
  would run the written text instead, with stale or missing values.
- **Not a Jupyter language:** a plain `python` (or `sh`…) block runs in its
  own process under Babel, not in a kernel. Only `jupyter-*` blocks, as
  emacs-jupyter defines them, are code cells.
- **src blocks with no language or another language:** shown as literal
  listings, highlighted when JupyterLab knows the language.

These blocks are not executable cells. Their listing shows a header line:
the language, the block's own header arguments, what it inherits, and the
reason it doesn't run (e.g. `not run here: :eval no`).

Code cells show their hidden header line too: `#+name`, the block's own
arguments, and the inherited ones (from heading properties and
`#+PROPERTY`). The server computes all of this with the same rules it uses
to decide what runs.

Other blocks render as Org's HTML export shows them:

- `example` → literal text
- `quote`, `center`, `verse` → formatted text
- `comment` → hidden
- `export html` → sanitized HTML; other export back ends are hidden
- special blocks (`#+begin_note`) → `<div>`
- `COMMENT` subtrees → hidden in the rendered view (Org does not export them)

The `#+begin_…` lines show only while editing, as they do in Emacs.

The kernel language is the most common `jupyter-*` src language (otherwise
`jupyter-python`). The kernel name is the resolved `:kernel` of the first
block that runs.

### Outputs and results

**Outputs** are written as emacs-jupyter writes them, in its priority
order: `text/org`, SVG, JPEG, PNG, HTML, Markdown, LaTeX, then plain text.
Output types Org can't hold (Plotly, widget views) are not stored, as in
emacs-jupyter. A widget keeps only its text form.

**Results** follow the block's resolved `:results` (merged by group, as
Babel does):
- `replace` (the default) rewrites them;
- `silent`, `none` and `discard` leave whatever the file had;
- `append` and `prepend` add the new result after or before the existing
  one.

`:file` (with `:output-dir`, or `:file-ext` plus the block's `#+name`)
decides where an image is written. Other images go to `.ob-jupyter/`.
Neither can be written outside the server root.

### Cells made in JupyterLab

- A copied or split cell keeps the block's header line, but not its
  `#+name` or results, because Org names must be unique.
- A new cell gets the `:session`/`:kernel`/`:async` arguments its
  neighbour sets on its own begin line, so emacs-jupyter runs it in the
  same session. Arguments inherited from `#+PROPERTY` aren't copied.

**Not runnable in JupyterLab:** `#+CALL:` lines and inline
`src_lang{…}` code. They render as Org shows them: the call line with its
result, and inline code followed by its `{{{results(…)}}}` value.

### Saving

**Lossless unless edited:** the metadata holds every byte the notebook model
can't represent. Any part you didn't change in Jupyter is written back
exactly as it was, and outputs equal to the existing `#+RESULTS:` keep their
original text.

**Unsaved state:** JupyterLab writes kernel metadata into a notebook when
a kernel connects. Org never stores that, so an Org notebook only shows
as unsaved when something written to the file, or its trust, has changed.
Autosave therefore doesn't rewrite untouched files.

### Trust

Jupyter's [trust model](https://jupyter-server.readthedocs.io/en/stable/operators/security.html)
applies to Org files as to `.ipynb` files: saving a notebook whose outputs
are all trusted (run in this JupyterLab, or trusted with *Trust Notebook*)
records a signature in Jupyter's signature database, and a notebook whose
signature matches opens trusted.

An `.ipynb` is signed on its JSON; an Org file is signed on its bytes and
those of the files its results link to (images). So:

- trust survives closing and reopening the file, and a save that changes
  nothing writes the same bytes;
- any change made outside JupyterLab, to the Org text (an edit, a block run
  in Emacs) or to a linked image, makes the file untrusted until you trust it
  again, as for an `.ipynb` edited elsewhere;
- `jupyter trust` (the command line tool) reads `.ipynb` JSON only: trust Org
  files from JupyterLab, or with `POST /api/contents/<path>/trust`.

### Rendering and highlighting

Prose cells of Org notebooks are rendered as Org (headlines, TODO keywords,
tags, emphasis, links, lists, tables, blocks, `#+TITLE`, LaTeX) with
[uniorg](https://github.com/rasendubi/uniorg). Only these cells use it:
JupyterLab still sanitizes the HTML and typesets math, and kernel Markdown
outputs are not affected. Org headings collapse like Markdown headings.

Prose cells and `.org` files opened with *Open With → Editor* get Org syntax
highlighting in the current theme's colours. Src blocks are highlighted in
their own language: Python (`python`, `jupyter-python`, `ipython`), shell, R,
Julia, SQL, JavaScript, Emacs Lisp, C/C++/Java, YAML and Markdown.

In Org notebooks, the cell-type menu calls prose cells **Org**, not
"Markdown", because that's what they hold.

## Emacs: org-jupyterlab

`emacs/` holds org-jupyterlab, the Emacs package released with jupyter-org
(same version). It needs Emacs 29.1, [emacs-jupyter](https://github.com/emacs-jupyter/jupyter)
and [uv](https://docs.astral.sh/uv/).

### Installing it

With straight.el:

```elisp
(straight-use-package
 '(org-jupyterlab :type git :host github :repo "asanchez75/jupyter-org"
                  :files ("emacs/*.el")))
```

Loading it changes nothing; its commands are autoloaded. Org needs the
`jupyter` Babel language, as for any emacs-jupyter use:

```elisp
(org-babel-do-load-languages 'org-babel-load-languages
                             (append org-babel-load-languages '((jupyter . t))))
```

### Using it

1. `M-x org-jupyterlab-start` and pick the folder to serve (default: the
   project root). The first time, it asks for a uv environment (created if
   missing, saved with Customize) and installs JupyterLab and the jupyter-org
   release of the same version into it, in the background
   (`*org-jupyterlab-install*`), then starts the server.
2. In an Org file, `M-x org-jupyterlab-insert-header` adds:

   ```org
   #+PROPERTY: header-args:jupyter-python :session (org-jupyterlab-session) :kernel python3 :async yes
   ```

   `C-c C-c` then runs blocks in the kernel JupyterLab uses for that file. If
   no workspace serves the file yet, Emacs offers to start one.
3. `M-x org-jupyterlab-open-in-lab` opens the file in the browser, on the
   same kernel. Emacs reloads the file when the browser saves it.
4. `M-x org-jupyterlab-stop` stops a workspace and its kernels. Servers stop
   when Emacs exits.

A workspace is a folder served by its own JupyterLab: its own port, a token
Emacs generates (passed in `JUPYTER_TOKEN`, so it does not show in `ps`),
and its own layout directory. Several can run at once. The link
`org-jupyterlab-open-in-lab` opens carries the token, so it lands in the
browser history; it stops working when the server stops.

| Setting | Default | |
|---|---|---|
| `org-jupyterlab-venv` | asked on first use | the uv environment |
| `org-jupyterlab-extra-packages` | none | more packages to install into it |
| `org-jupyterlab-first-port` | 8888 | first port tried |
| `org-jupyterlab-default-kernel` | `python3` | kernel of a file that has none yet |
| `org-jupyterlab-auto-revert` | `t` | revert the buffer when the browser saves |
| `org-jupyterlab-start-timeout` | 60 | seconds to wait for a server |

To change the environment: `M-x org-jupyterlab-choose-environment`.
Updating the package to a new release installs the matching jupyter-org
the next time a workspace starts.

## Development

### Setup

```sh
uv venv .venv && uv pip install --python .venv/bin/python -e '.[test]' jupyterlab ipykernel
cd labextension && npm install && PATH=../.venv/bin:$PATH npm run build && cd ..
ln -sfn "$PWD/jupyter_org/labextensions/jupyter-org" .venv/share/jupyter/labextensions/jupyter-org
.venv/bin/jupyter lab --ServerApp.jpserver_extensions="{'jupyter_org': True}"
```

An editable install does not install the `etc/jupyter` config file, so the
extension is enabled on the command line. Every build of the package also
builds the browser extension (Node.js needed); set `SKIP_JUPYTER_BUILDER=1` to
skip that, e.g. to run only the Python tests.

- TypeScript changes: `npm run build` in `labextension/`, then reload the page.
- Python changes: restart the server.

### Tests

```sh
.venv/bin/python -m pytest -q tests
```

Some tests compare the parser with real Org: `tests/org_oracle.el` runs Emacs
in batch mode and reports, for each src block, what Org and Babel make of it
(language, body, whether it runs, kernel, `:results`, `:file`…). The tests
check that the plugin agrees. They are skipped when `emacs` is not installed.
To test against the Org your Emacs loads instead of the built-in one, set
`ORG_ORACLE_LOAD_PATH` (e.g. `~/.emacs.d/straight/build/org`).

The Emacs package's tests (emacs-jupyter must be on the load path, here with
`-f package-initialize`):

```sh
emacs -Q --batch -L emacs -L emacs/test -f package-initialize \
  -l org-jupyterlab-test -f ert-run-tests-batch-and-exit
```

The test that starts a real JupyterLab runs when `ORG_JUPYTERLAB_TEST_VENV`
names an environment where `org-jupyterlab-install` installed the current
version; otherwise it is skipped.

### Releases

`.github/workflows/build.yml` runs on every push and pull request: the tests
(with Emacs), the wheel and sdist build, a check of the wheel contents and a
smoke test in a clean environment. When a `v*` tag is pushed, it also creates
the GitHub release with the wheel and sdist attached.

To release:

1. Set the version in `pyproject.toml`, `labextension/package.json` and
   `emacs/org-jupyterlab.el` (its `Version:` header and
   `org-jupyterlab-version`; the Emacs tests check that they agree).
2. Commit, then `git tag -a vX.Y.Z -m "jupyter-org X.Y.Z" && git push origin vX.Y.Z`.

The workflow fails if the tag does not match the version in `pyproject.toml`.
