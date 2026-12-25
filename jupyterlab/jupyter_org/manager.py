"""Jupyter contents managers that serve ``.org`` files as notebooks.

Nothing is written to disk except the ``.org`` file itself and, when a cell
produces an image, the image file (content-addressed, emacs-jupyter layout).
No ``.ipynb`` is ever created.

Trust. Jupyter trusts a notebook when the notary's signature database holds
an HMAC of its content, stored when the user saves it with every output
trusted. For ``.ipynb`` files that content is the notebook JSON. An Org file
is signed on its own bytes instead: the Org text exactly as written, and the
bytes of every file its results link to (images). A notebook rebuilt from Org
cannot be signed, because what Org does not store (cell ids, execution counts,
output metadata) differs on every read. The digest is checked against the
bytes the notebook was parsed from, in the same read, and computed on save
from the text just written, so neither side re-reads a file that may have
changed in between.
"""

from __future__ import annotations

import hmac
import os
from pathlib import Path, PurePath

import nbformat
from jupyter_server.base.handlers import AuthenticatedFileHandler
from jupyter_server.services.contents.filemanager import (
    AsyncFileContentsManager,
    FileContentsManager,
)
from jupyter_server.services.contents.largefilemanager import (
    AsyncLargeFileManager,
    LargeFileManager,
)
from tornado.web import StaticFileHandler
from traitlets import Bool, List, Unicode, default
from traitlets.config import Configurable

from . import orgnb


# Separates Org digests from those nbformat computes over notebook JSON (in
# the same database): every field is length-prefixed, so the stream starts
# with a zero byte, while nbformat's starts with a JSON key ("cells"...).
_DIGEST_TAG = b"jupyter-org trust v1"


def _recording(load: orgnb.Loader, seen: dict) -> orgnb.Loader:
    """``load``, recording what it returned for each link target (None too)."""
    def wrapped(target: str):
        if target not in seen:
            seen[target] = load(target)
        return seen[target]
    return wrapped


class OrgFilesHandler(AuthenticatedFileHandler):
    """Serves /files/, with the images of ``org_output_dir``.

    Org text cells show images from their files, and Jupyter does not serve
    files in a hidden directory such as ``.ob-jupyter``.
    """

    def validate_absolute_path(self, root: str, absolute_path: str) -> str:
        path = os.path.relpath(absolute_path, os.path.abspath(root))
        if self.contents_manager._is_org_image(path):
            # Tornado's checks (inside root, a file), not the hidden-file one.
            return StaticFileHandler.validate_absolute_path(self, root, absolute_path)
        return super().validate_absolute_path(root, absolute_path)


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

    @default("files_handler_class")
    def _files_handler_class_default(self):
        handler = super()._files_handler_class_default()
        return OrgFilesHandler if handler is AuthenticatedFileHandler else handler

    def _is_org_image(self, path: str) -> bool:
        """Whether ``path`` is an image right in an ``org_output_dir``."""
        p = PurePath(path)
        out = PurePath(self.org_output_dir).parts
        folder = p.parent.parts
        if not out or folder[-len(out):] != out:
            return False
        visible = (*folder[:-len(out)], p.name)
        return (p.suffix.lower() in orgnb.IMAGE_EXT
                and not any(part.startswith(".") for part in visible))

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
        """Parse Org text, its code cells marked trusted if it is signed."""
        load, _ = self._org_io(os_path)
        linked: dict = {}
        nb = orgnb.reads(text, load=_recording(load, linked))
        if capture_validation_error is not None:
            try:
                nbformat.validate(nb)
            except nbformat.ValidationError as e:
                capture_validation_error["ValidationError"] = e
        # Decided here, on the bytes just parsed: see mark_trusted_cells.
        trusted = self.notary.store.check_signature(self._org_digest(text, linked),
                                                    self.notary.algorithm)
        if not trusted:
            self.log.warning("Notebook %s is not trusted", os_path)
        self.notary.mark_cells(nb, trusted)
        return nb

    def _org_serialize(self, os_path: str, nb) -> tuple[str, dict]:
        """The Org text of ``nb``, and the bytes of the files it links to.

        The bytes are those this save wrote or compared with the notebook's
        outputs, not a later read of the files.
        """
        load, attach = self._org_io(os_path)
        linked: dict = {}

        def attaching(data: bytes, *args) -> str:
            target = attach(data, *args)
            linked[target] = data
            return target

        text = orgnb.writes(nb, attach=attaching, load=_recording(load, linked))
        # Links this save neither wrote nor compared (results left as they
        # were): read them as a later load of the file will.
        orgnb.reads(text, load=_recording(load, linked))
        return text, linked

    def _org_digest(self, text: str, linked: dict) -> str:
        """HMAC, with the notary's key, of Org text and the files it links to."""
        h = hmac.new(self.notary.secret, digestmod=self.notary.digestmod)

        def put(part: bytes) -> None:
            h.update(len(part).to_bytes(8, "big"))
            h.update(part)

        put(_DIGEST_TAG)
        put(text.encode("utf-8"))
        for target in sorted(linked):
            data = linked[target]
            put(target.encode("utf-8"))
            put(b"\x00" if data is None else b"\x01" + data)  # missing / present
        return h.hexdigest()

    def _org_sign(self, text: str, linked: dict, path: str, *, _retrying: bool = False) -> None:
        """Store the digest, recreating a corrupted store as check_and_sign does."""
        try:
            self.notary.store.store_signature(self._org_digest(text, linked),
                                              self.notary.algorithm)
        except Exception:
            if _retrying:
                raise
            self.log.warning("Signature store for notebook %s is corrupted or unavailable; "
                             "recreating the store.", path, exc_info=True)
            self.notary.store = self.notary.store_factory()
            self._org_sign(text, linked, path, _retrying=True)

    def _org_write(self, os_path: str, nb) -> None:
        """Write ``nb`` as Org; sign it if all its code cells are trusted."""
        trusted = self.notary.check_cells(nb)  # as check_and_sign decides
        text, linked = self._org_serialize(os_path, nb)
        with self.atomic_writing(os_path, text=True, encoding="utf-8", newline="") as f:
            f.write(text)
        if trusted:
            self._org_sign(text, linked, os_path)
        else:
            self.log.warning("Notebook %s is not trusted", os_path)

    def _org_trust_text(self, os_path: str, path: str) -> None:
        """Sign an Org file as it is on disk (explicit trust)."""
        with open(os_path, "rb") as f:
            text = f.read().decode("utf-8")
        load, _ = self._org_io(os_path)
        linked: dict = {}
        orgnb.reads(text, load=_recording(load, linked))
        self.log.warning("Trusting notebook %s", path)
        self._org_sign(text, linked, path)

    def check_and_sign(self, nb, path="", **kwargs):
        # An Org notebook is signed once its text is written: _save_notebook.
        if not self._is_org(path):
            super().check_and_sign(nb, path, **kwargs)

    def mark_trusted_cells(self, nb, path=""):
        # An Org notebook is marked as it is parsed (_org_parse), from the
        # bytes it was parsed from: checking here would read the file again.
        if not self._is_org(path):
            super().mark_trusted_cells(nb, path)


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
        self._org_write(os_path, nb)

    async def trust_notebook(self, path):
        if not self._is_org(path):
            return await super().trust_notebook(path)
        self._org_trust_text(self._get_os_path(path.strip("/")), path)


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
        self._org_write(os_path, nb)

    def trust_notebook(self, path):
        if not self._is_org(path):
            return super().trust_notebook(path)
        self._org_trust_text(self._get_os_path(path.strip("/")), path)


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
