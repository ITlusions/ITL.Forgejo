"""Stylesheet for the 'integrations' area. Add rules to CSS; they load after the shared layer (see base.styles)."""

from .registry import register

CSS = """
    .int-search { flex: 1; min-width: 220px; display: flex; align-items: center; gap: 8px; border: 1px solid var(--line);
      border-radius: var(--radius-sm); background: var(--surface); padding: 0 10px; height: var(--control-h); }
    .int-search input { border: 0; flex: 1; height: 100%; padding: 0; outline: 0; min-width: 0; background: transparent; }
    .int-search:focus-within { outline: 2px solid var(--focus); }
    .int-search i { color: var(--muted); }
    .int-meta { font-size: .82rem; margin-bottom: 8px; }
    #ciTable td.chev { text-align: right; color: var(--muted); width: 32px; }
    #ciTable tr.row-link:hover td { background: var(--hover); }
    .int-bd-names { margin: 0 0 10px; font-weight: 600; color: var(--ink); overflow-wrap: anywhere; }
    .acc-confirm { margin-top: 12px; }
    .acc-confirm b { color: var(--ink); }
    .int-rp-all { display: flex; margin-bottom: 4px; }
    .int-rp-group h3 { font-size: .86rem; margin: 10px 0 4px; }
    .int-rp-row { display: flex; align-items: center; gap: 8px; padding: 3px 0; }
    .int-rp-row input:disabled + span { color: var(--muted); }
    .cmd [data-bulk-count] { margin-left: 8px; font-size: .8rem; color: var(--muted); }

    /* Phone: each row becomes a card; the cell's data-label is its caption (design: Phone-Integrations) */
    @media (max-width: 640px) {
      .int-table thead { display: none; }
      .int-table, .int-table tbody, .int-table tr, .int-table td { display: block; width: 100%; }
      .int-table tbody tr { position: relative; padding: 10px 12px 10px 44px; border-bottom: 1px solid var(--line); }
      .int-table tbody tr:last-child { border-bottom: 0; }
      .int-table td { border: 0; padding: 2px 0; }
      .int-table td.sel { position: absolute; left: 10px; top: 12px; width: auto; padding: 0; }
      .int-table td.int-name { font-size: .95rem; padding-bottom: 4px; }
      .int-table td[data-label] { display: flex; gap: 8px; justify-content: space-between; align-items: center; }
      .int-table td[data-label]::before { content: attr(data-label); color: var(--muted); font-size: .76rem; flex: none; }
      .int-table td.chev { display: none; }
    }
"""

register("integrations", CSS, pages=("integrations",))
