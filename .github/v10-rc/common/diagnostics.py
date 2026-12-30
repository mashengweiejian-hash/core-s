"""Public CI diagnostics only. Never process a local or private run."""
from pathlib import Path
import hashlib
import os
import re
import secrets
import subprocess
import sys


def public():
    if (sys.platform not in ("linux", "win32") or os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("GITHUB_REPOSITORY") != "mashengweiejian-hash/core-s"
            or os.getenv("CORE_RUNNER_ENVIRONMENT") != "github-hosted"):
        raise RuntimeError("requires an isolated public GitHub runner")
