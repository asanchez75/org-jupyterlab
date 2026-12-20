"""Jupyter contents managers that serve ``.org`` files as notebooks.

Nothing is written to disk except the ``.org`` file itself and, when a cell
produces an image, the image file (content-addressed, emacs-jupyter layout).
No ``.ipynb`` is ever created.
"""

from __future__ import annotations

import os
from pathlib import Path

import nbformat
from jupyter_server.services.contents.filemanager import (
    AsyncFileContentsManager,
    FileContentsManager,
)
from jupyter_server.services.contents.largefilemanager import (
    AsyncLargeFileManager,
    LargeFileManager,
)
from traitlets import Bool, List, Unicode
from traitlets.config import Configurable

from . import orgnb


class _OrgMixin(Configurable):
    org_extensions = List(
        Unicode(), default_value=[".org"], config=True,
        help="File extensions handled as Org notebooks.",
    )
    org_default_to_notebook = Bool(
        True, config=True,
        help="Report Org files as type 'notebook' when no type is requested "
             "(directory listings, plain GET). Explicit type='file' always "
             "returns the raw text, so the text editor keeps working.",
    )
    org_output_dir = Unicode(
        ".ob-jupyter", config=True,
        help="Directory (relative to the Org file) where image outputs are stored.",
    )

    def _is_org(self, path: str) -> bool:
        return os.path.splitext(str(path))[1].lower() in self.org_extensions

    def _org_type(self, path, type):
        if type is None and self.org_default_to_notebook and self._is_org(path):
            os_path = self._get_os_path(path.strip("/"))
            if os.path.isfile(os_path):
                return "notebook"
        return type

    def _org_io(self, os_path: str):
        org_dir = Path(os_path).parent
        root = Path(self.root_dir)
        return (orgnb.make_loader(org_dir, root),
                orgnb.make_attacher(org_dir, root, self.org_output_dir))

    def _org_parse(self, text: str, os_path: str, capture_validation_error):
        load, _ = self._org_io(os_path)
        nb = orgnb.reads(text, load=load)
        if capture_validation_error is not None:
            try:
                nbformat.validate(nb)
            except nbformat.ValidationError as e:
                capture_validation_error["ValidationError"] = e
        return nb

    def _org_serialize(self, os_path: str, nb) -> str:
        load, attach = self._org_io(os_path)
        return orgnb.writes(nb, attach=attach, load=load)


class AsyncOrgMixin(_OrgMixin):
    """Org support for an async, file-based contents manager."""

    async def get(self, path, content=True, type=None, format=None, require_hash=False):
        return await super().get(path, content=content, type=self._org_type(path, type),
                                 format=format, require_hash=require_hash)

    async def _read_notebook(self, os_path, as_version=4, capture_validation_error=None, raw=False):
        if not self._is_org(os_path):
            return await super()._read_notebook(os_path, as_version, capture_validation_error, raw)
        answer = await self._read_file(os_path, "text", raw)
        nb = self._org_parse(answer[0], os_path, capture_validation_error)
        return (nb, answer[2]) if raw else nb

    async def _save_notebook(self, os_path, nb, capture_validation_error=None):
        if not self._is_org(os_path):
            return await super()._save_notebook(os_path, nb, capture_validation_error)
        text = self._org_serialize(os_path, nb)
        with self.atomic_writing(os_path, text=True, encoding="utf-8", newline="") as f:
            f.write(text)


class SyncOrgMixin(_OrgMixin):
    """Org support for a synchronous, file-based contents manager."""

    def get(self, path, content=True, type=None, format=None, require_hash=False):
        return super().get(path, content=content, type=self._org_type(path, type),
                           format=format, require_hash=require_hash)

    def _read_notebook(self, os_path, as_version=4, capture_validation_error=None, raw=False):
        if not self._is_org(os_path):
            return super()._read_notebook(os_path, as_version, capture_validation_error, raw)
        answer = self._read_file(os_path, "text", raw=raw)
        nb = self._org_parse(answer[0], os_path, capture_validation_error)
        return (nb, answer[2]) if raw else nb

    def _save_notebook(self, os_path, nb, capture_validation_error=None):
        if not self._is_org(os_path):
            return super()._save_notebook(os_path, nb, capture_validation_error)
        text = self._org_serialize(os_path, nb)
        with self.atomic_writing(os_path, text=True, encoding="utf-8", newline="") as f:
            f.write(text)


class OrgContentsManager(AsyncOrgMixin, AsyncLargeFileManager):
    """jupyter_server's default contents manager, with Org support."""


class SyncOrgContentsManager(SyncOrgMixin, LargeFileManager):
    """Synchronous variant, for servers configured with a sync manager."""


def with_org_support(base: type) -> type:
    """Return ``base`` with Org support layered on top.

    This composes with other custom file-based managers (e.g. Jupytext's)
    instead of replacing them. The result is named ``OrgContentsManager``, so
    ``c.OrgContentsManager.<option>`` configures it whatever the base is.
    Raises TypeError for a manager that does not work on local files.
    """
    if issubclass(base, _OrgMixin):
        return base
    if base is AsyncLargeFileManager:
        return OrgContentsManager
    if base is LargeFileManager:
        return SyncOrgContentsManager
    if issubclass(base, AsyncFileContentsManager):
        mixin = AsyncOrgMixin
    elif issubclass(base, FileContentsManager):
        mixin = SyncOrgMixin
    else:
        raise TypeError(f"{base.__module__}.{base.__name__} does not store files on disk")
    return type("OrgContentsManager", (mixin, base), {"__module__": __name__})
