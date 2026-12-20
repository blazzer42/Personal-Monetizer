"""Every test runs against a throwaway copy of config/ and an empty content/ folder."""
import os
import shutil
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
_TMP = Path(tempfile.mkdtemp(prefix="pm-test-"))
shutil.copytree(_REPO / "config", _TMP / "config")
for sub in ("signals", "ideas", "drafts", "analytics"):
    (_TMP / "content" / sub).mkdir(parents=True)
os.environ["PM_ROOT"] = str(_TMP)
os.environ.pop("GITHUB_TOKEN", None)
os.environ.pop("APP_PASSWORD", None)
