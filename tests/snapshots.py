"""Compact reference results for the page and handler tests.

Each page, status code, recorded write and audit entry the tests check is stored in `tests/snapshots/<area>.json`.
HTML is stored as a short digest of the whitespace-normalised page, everything else verbatim, so the files stay small
and diffs are readable.

    snap = Snapshots("manage")
    snap.check(value)                  # compare against the stored reference
    snap.check(page_html, html=True)   # HTML: compare normalised digests

A changed page fails the test. If the change is intended, regenerate with `UPDATE_SNAPSHOTS=1 pytest` and review the
diff of `tests/snapshots/`.
"""

import hashlib
import json
import os
from pathlib import Path

from htmlcmp import normalize

DIRECTORY = Path(__file__).resolve().parent / "snapshots"
UPDATING = os.environ.get("UPDATE_SNAPSHOTS") == "1"


def _digest(html: str) -> str:
    normalized = normalize(html)
    return f"sha256:{hashlib.sha256(normalized.encode()).hexdigest()[:20]} len:{len(normalized)}"


def _test_id() -> str:
    # "tests/manage/test_pages.py::test_x[param] (call)" while a test runs
    return os.environ.get("PYTEST_CURRENT_TEST", "").rsplit(" ", 1)[0]


_STORES: dict[str, dict] = {}


class Snapshots:
    def __init__(self, area: str):
        self.path = DIRECTORY / f"{area}.json"
        # One copy per area, shared by every module that names it: separate copies would overwrite each
        # other's updates when the file is regenerated.
        if area not in _STORES:
            _STORES[area] = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.data = _STORES[area]
        self._calls: dict[str, int] = {}

    def _key(self) -> str:
        test = _test_id()
        self._calls[test] = self._calls.get(test, 0) + 1
        return f"{test}#{self._calls[test]}"

    def _save(self) -> None:
        DIRECTORY.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")

    def check(self, value, *, html: bool = False) -> None:
        stored_form = _digest(value) if html else value
        key = self._key()
        if UPDATING:
            self.data[key] = stored_form
            self._save()
            return
        assert key in self.data, f"no stored reference for {key}; run with UPDATE_SNAPSHOTS=1 if this test is new"
        assert self.data[key] == stored_form, f"{key} differs from its stored reference"

