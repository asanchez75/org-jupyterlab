# org-jupyterlab

An Emacs package that opens Org files in JupyterLab as notebooks and shares
the kernel between Emacs and the browser: `C-c C-c` in Emacs and Shift+Enter
in JupyterLab run in the same kernel, on the same `.org` file (no `.ipynb`, no
sync step).

```
Emacs (emacs-jupyter) ──edits──▶  notes.org  ◀──opens/saves── JupyterLab
                                      │
                                      └── .ob-jupyter/<sha1>.png   (image outputs)
```

It needs Emacs 29.1, [emacs-jupyter](https://github.com/emacs-jupyter/jupyter)
and [uv](https://docs.astral.sh/uv/). It installs JupyterLab and
**jupyter-org**, the JupyterLab plugin in [`jupyterlab/`](jupyterlab/), for
you.

## Repository layout

| Path | What |
|---|---|
| `org-jupyterlab*.el` | the Emacs package |
| `test/` | the Emacs package's tests |
| [`jupyterlab/`](jupyterlab/) | jupyter-org, the JupyterLab plugin (Python server extension and browser extension); see its [README](jupyterlab/README.md) |

The Emacs package does not build the plugin. CI builds the plugin's wheel and
publishes it on this repository's
[GitHub releases](https://github.com/asanchez75/org-jupyterlab/releases); the
Emacs package installs the wheel of its own version (`org-jupyterlab-version`)
from there. The same wheel works without Emacs:

```sh
pip install https://github.com/asanchez75/org-jupyterlab/releases/download/v0.1.4/jupyter_org-0.1.4-py3-none-any.whl
```

## Installing


With `package-vc` (Emacs 29.1 or later):

```elisp
(package-vc-install "https://github.com/asanchez75/org-jupyterlab")
```

With straight.el:

```elisp
(straight-use-package
 '(org-jupyterlab :type git :host github :repo "asanchez75/org-jupyterlab"))
```

Loading it changes nothing; its commands are autoloaded. Org needs the
`jupyter` Babel language, as for any emacs-jupyter use:

```elisp
(org-babel-do-load-languages 'org-babel-load-languages
                             (append org-babel-load-languages '((jupyter . t))))
```

## Using it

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

The plugin's setup and tests are in [jupyterlab/README.md](jupyterlab/README.md#development).

The Emacs package's tests (emacs-jupyter must be on the load path, here with
`-f package-initialize`), from the repository root:

```sh
emacs -Q --batch -L . -L test -f package-initialize \
  -l org-jupyterlab-test -f ert-run-tests-batch-and-exit
```

The test that starts a real JupyterLab runs when `ORG_JUPYTERLAB_TEST_VENV`
names an environment where `org-jupyterlab-install` installed the current
version; otherwise it is skipped.

## Releases

`.github/workflows/build.yml` runs on every push to `master` and every pull
request: the Emacs tests, and, when `jupyterlab/` changed, the plugin's tests,
the wheel and sdist build, a check of the wheel contents and a smoke test in a
clean environment.

On a push to `master` that changes `jupyterlab/`, if no release `vX.Y.Z`
exists yet for the version in `jupyterlab/pyproject.toml`, CI creates it (and
its tag) with the wheel and sdist attached. A published wheel never changes:
when the release already exists, CI builds and tests the wheel but does not
publish it. To publish plugin changes, bump the version.

To release a new version, set it in all four places in one commit, then push
to `master` (the Emacs tests check that the Emacs and Python versions agree):

1. `jupyterlab/pyproject.toml`
2. `jupyterlab/labextension/package.json`
3. `org-jupyterlab.el`: its `Version:` header
4. `org-jupyterlab.el`: `org-jupyterlab-version`

The Emacs package pins the plugin version: users get the new wheel when they
update the Emacs package, the next time a workspace starts.
