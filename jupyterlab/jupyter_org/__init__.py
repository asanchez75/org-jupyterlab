"""Serve Org-mode files as Jupyter notebooks, parsed directly, no .ipynb.

This is a Jupyter server extension. When it is enabled (the package installs
``etc/jupyter/jupyter_server_config.d/jupyter_org.json``), it layers Org
support onto the server's configured contents manager during the *link*
phase, before the contents manager is created.
"""

from .manager import OrgContentsManager, SyncOrgContentsManager, with_org_support
from .orgnb import reads, writes

__version__ = "0.1.4"
__all__ = ["reads", "writes", "OrgContentsManager", "SyncOrgContentsManager", "with_org_support"]


def _jupyter_server_extension_points():
    return [{"module": "jupyter_org"}]


def _link_jupyter_server_extension(serverapp):
    """Runs before the contents manager is instantiated."""
    base = serverapp.contents_manager_class
    try:
        serverapp.contents_manager_class = with_org_support(base)
    except TypeError as e:
        serverapp.log.warning("jupyter_org: Org files not enabled: %s", e)


def _load_jupyter_server_extension(serverapp):
    from .manager import _OrgMixin
    cm = serverapp.contents_manager
    if isinstance(cm, _OrgMixin):
        base = next(c for c in type(cm).__mro__ if not issubclass(c, _OrgMixin))
        serverapp.log.info("jupyter_org: serving %s files as notebooks (on %s)",
                           ", ".join(cm.org_extensions), base.__name__)
