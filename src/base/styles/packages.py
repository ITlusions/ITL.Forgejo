"""Stylesheet for the 'packages' area. Not in the design; built from the same components so it fits.

Covers the catalog (/manage/packages) and the detail pages, which are rendered through the same page key.
"""

from .registry import register

CSS = """
    form.inline-act { display: inline-flex; margin: 0; }
    .pk-tiles { margin-bottom: 14px; }
    .tile.amber .tile-value { color: var(--amber); }
    .pk-owners { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
    .pk-owners .pill { padding: 3px 11px; color: var(--text); }
    .pk-owners .pill:hover { text-decoration: none; background: #e6e6e6; }
    .pk-owners .pill.pill-green { color: var(--green); }
    .pk-filters input[type=text] { flex: 1; min-width: 220px; max-width: 360px; }
    .pk-table td { vertical-align: top; }
    .pk-table td code { overflow-wrap: anywhere; }
    .card + .banner { margin-top: 14px; }
    .banner + .card, .banner + .banner { margin-top: 0; }
    .banner ul { margin: 6px 0 0; padding-left: 1.2rem; }
    .pk-plain { margin: 0; }
    .pk-gap { margin-top: 12px; }
    .pk-tail { margin-bottom: 0; }
    .pk-sub { margin: 14px 0 6px; font-size: .9rem; }
    .pk-wrap { overflow-wrap: anywhere; }
    .pk-flush { padding: 0; overflow: hidden; }
    .pk-flush-head { padding: 12px 16px; border-bottom: 1px solid var(--line); }
    .pk-flush > table.data { margin: 0; }
    details summary { cursor: pointer; font-size: .82rem; }
    .pk-pre { margin: 8px 0 0; max-height: 60vh; overflow: auto; white-space: pre; display: block; padding: 10px 12px; }
    .card svg { max-width: 100%; height: auto; }
"""

register("packages", CSS, pages=("packages",))
