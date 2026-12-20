import json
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
        out = subprocess.run([EMACS, "-Q", "--batch", "-l", el, str(f)],
                             capture_output=True, text=True, timeout=60, check=True).stdout
        return json.loads(out or "[]")

    return run
