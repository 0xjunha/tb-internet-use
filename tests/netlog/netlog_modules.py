"""Import the modules of `netlog/`, which import each other by their bare names since they run as scripts."""

import importlib
import sys
from pathlib import Path
from types import ModuleType

NETLOG_DIR = Path(__file__).parents[2] / "netlog"


def netlog_module(name: str) -> ModuleType:
    """Import the module `netlog/<name>.py` after putting its folder on `sys.path`, as `summarize.py` does for `netrecord.py`."""
    if str(NETLOG_DIR) not in sys.path:
        sys.path.insert(0, str(NETLOG_DIR))
    return importlib.import_module(name)
