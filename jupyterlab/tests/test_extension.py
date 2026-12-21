"""The server-extension wiring: Org support is layered onto whatever
file-based contents manager the server is configured with."""

import logging
import types

import pytest
from jupyter_server.services.contents.largefilemanager import AsyncLargeFileManager, LargeFileManager
from jupyter_server.services.contents.manager import ContentsManager

import jupyter_org
from jupyter_org import OrgContentsManager, SyncOrgContentsManager, with_org_support


class CustomAsync(AsyncLargeFileManager):
    """Stands in for another plugin's manager (e.g. Jupytext's)."""

    def custom(self):
        return "still here"


def fake_server(cls):
    return types.SimpleNamespace(contents_manager_class=cls, log=logging.getLogger("t"))


def test_extension_point_is_declared():
    assert jupyter_org._jupyter_server_extension_points() == [{"module": "jupyter_org"}]


@pytest.mark.parametrize("base, expected", [
    (AsyncLargeFileManager, OrgContentsManager),
    (LargeFileManager, SyncOrgContentsManager),
    (OrgContentsManager, OrgContentsManager),
])
def test_link_wraps_default_managers(base, expected):
    app = fake_server(base)
    jupyter_org._link_jupyter_server_extension(app)
    assert app.contents_manager_class is expected


def test_link_composes_with_another_custom_manager(tmp_path):
    app = fake_server(CustomAsync)
    jupyter_org._link_jupyter_server_extension(app)
    cls = app.contents_manager_class
    assert issubclass(cls, CustomAsync) and cls.__name__ == "OrgContentsManager"
    cm = cls(root_dir=str(tmp_path))
    assert cm.custom() == "still here" and cm.org_extensions == [".org"]


def test_link_leaves_non_file_managers_alone():
    app = fake_server(ContentsManager)
    jupyter_org._link_jupyter_server_extension(app)
    assert app.contents_manager_class is ContentsManager


def test_options_configurable_by_one_name_whatever_the_base(tmp_path):
    from traitlets.config import Config
    c = Config()
    c.OrgContentsManager.org_output_dir = "figs"
    cm = with_org_support(CustomAsync)(root_dir=str(tmp_path), config=c)
    assert cm.org_output_dir == "figs"


def test_shipped_config_enables_the_extension():
    import json
    from pathlib import Path
    cfg = json.loads((Path(__file__).parents[1] / "jupyter-config/jupyter_server_config.d/jupyter_org.json").read_text())
    # jupyter_server reads only jpserver_extensions from config.d files
    assert cfg == {"ServerApp": {"jpserver_extensions": {"jupyter_org": True}}}
