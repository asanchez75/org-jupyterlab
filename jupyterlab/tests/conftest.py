import json
import os
import shutil
import subprocess

import pytest

EMACS = shutil.which("emacs")


@pytest.fixture
def org_oracle(tmp_path):
    """Ask a real Emacs/Org how it parses the src blocks of some Org text."""
    if not EMACS:
        pytest.skip("emacs not installed")

    def run(text: str):
        f = tmp_path / "oracle.org"
        f.write_text(text, encoding="utf-8")
        el = str(__import__("pathlib").Path(__file__).with_name("org_oracle.el"))
        # ORG_ORACLE_LOAD_PATH: use another Org (e.g. the one your Emacs
        # loads) instead of the one built into Emacs.
        load = os.environ.get("ORG_ORACLE_LOAD_PATH")
        args = [EMACS, "-Q", "--batch", *(["-L", load] if load else []), "-l", el, str(f)]
        out = subprocess.run(args,
                             capture_output=True, text=True, timeout=60, check=True).stdout
        return json.loads(out or "[]")

    return run
