"""Reusable components: buttons, form controls, cards, tables, status pills, chips, banners, tabs, empty states."""

from .registry import register_base

CSS = """
    /* ── Buttons ─────────────────────────────────────── */
    .btn { display: inline-flex; align-items: center; justify-content: center; gap: 7px; height: var(--control-h); padding: 0 16px;
      border-radius: var(--radius-sm); border: 1px solid var(--accent); background: var(--accent); color: var(--ink);
      font: inherit; font-weight: 600; font-size: .84rem; cursor: pointer; white-space: nowrap; }
    .btn:hover { background: var(--accent-dark); border-color: var(--accent-dark); text-decoration: none; }
    .btn-outline { background: var(--surface); border-color: var(--line); color: #222; }
    .btn-outline:hover { background: var(--hover); border-color: var(--line); }
    .btn-ghost { background: transparent; border-color: transparent; color: var(--text); font-weight: 500; }
    .btn-ghost:hover { background: var(--hover); border-color: transparent; }
    .btn-danger { background: var(--red); border-color: var(--red); color: #fff; }
    .btn-danger:hover { background: #a32317; border-color: #a32317; }
    .btn-sm { height: 28px; padding: 0 10px; font-size: .78rem; }
    .btn[disabled], .btn:disabled { opacity: .5; cursor: not-allowed; }
    .actions { display: flex; gap: 8px; flex-wrap: wrap; }
    .icon-btn { background: transparent; border: 0; width: 36px; height: 36px; border-radius: var(--radius-sm); display: inline-flex;
      align-items: center; justify-content: center; font-size: 1.05rem; color: #333; cursor: pointer; }
    .icon-btn:hover { background: var(--hover); text-decoration: none; }

    /* ── Form controls ───────────────────────────────── */
    input[type=text], input[type=email], input[type=search], input[type=password], input[type=url], input[type=number],
    select, textarea { font: inherit; font-size: .86rem; color: var(--ink); border: 1px solid #bbb; border-radius: var(--radius-sm);
      padding: 0 10px; height: var(--control-h); background: var(--surface); min-width: 0; }
    textarea { height: auto; padding: 7px 10px; }
    input::placeholder, textarea::placeholder { color: #767676; }
    input[type=text]:focus, input[type=email]:focus, input[type=search]:focus, select:focus, textarea:focus { outline: 2px solid var(--focus); outline-offset: 0; border-color: var(--focus); }
    label.field { display: flex; flex-direction: column; gap: 4px; font-size: .78rem; font-weight: 700; color: #333; min-width: 0; }
    label.field > .muted, label.field > .hint { font-weight: 400; }
    .check { display: inline-flex; align-items: center; gap: 8px; font-size: .86rem; color: var(--text); }
    .check input { accent-color: var(--ink); width: 16px; height: 16px; }
    .inline-form { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    .inline-form input[type=text] { flex: 1; min-width: 200px; }
    .form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; max-width: 640px; }
    .form-grid-4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px 14px; }
    .form-grid select, .form-grid input, .form-grid-4 select, .form-grid-4 input { width: 100%; }
    .filters, .flt { display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; align-items: center; }
    .filters select, .flt select { border-radius: 17px; font-size: .82rem; }
    .filters .search { flex: 1; min-width: 220px; display: flex; align-items: center; gap: 8px; border: 1px solid #bbb;
      border-radius: var(--radius-sm); padding: 0 10px; background: var(--surface); height: var(--control-h); }
    .filters .search input { border: 0; flex: 1; height: 100%; padding: 0; outline: 0; }
    .filters .search:focus-within { outline: 2px solid var(--focus); }
    .filters .search i { color: #777; }

    /* ── Cards, tiles, key/value lists ───────────────── */
    .card { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); padding: 16px; min-width: 0; }
    .card + .card { margin-top: 14px; }
    .card > h2:first-child, .card-title h2 { font-size: .95rem; margin-bottom: 10px; display: flex; align-items: center; gap: 8px; }
    .card-title { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 10px; }
    .card-title h2 { margin-bottom: 0; }
    .card h2 .more, .card-title .more { margin-left: auto; font-size: .78rem; font-weight: 400; }
    .grid-2 { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 14px; margin-top: 14px; }
    .grid-2 > .card + .card { margin-top: 0; }
    .grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; }
    .tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; }
    .tile { background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); padding: 14px 16px; min-width: 0; }
    .tile-label { font-size: .69rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }
    .tile-value { font-family: var(--heading-font); font-weight: 700; font-size: 1.75rem; color: var(--ink); line-height: 1.15; margin-top: 4px; }
    .tile-sub { font-size: .8rem; color: var(--muted); }
    .tile.green .tile-value { color: var(--green); }
    .tile.red .tile-value { color: var(--red); }
    .kv-list { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 32px; margin: 0; }
    .kv-list > div { display: flex; gap: 8px; font-size: .84rem; min-width: 0; }
    .kv-list dt { color: var(--muted); flex: none; width: 130px; }
    .kv-list dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }

    /* ── Tables ──────────────────────────────────────── */
    .tbl-wrap { position: relative; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); overflow-x: auto; max-width: 100%; }
    table.data { width: 100%; border-collapse: collapse; font-size: .84rem; }
    table.data th { text-align: left; font-size: .69rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase;
      color: var(--muted); background: var(--canvas); padding: 9px 12px; border-bottom: 1px solid var(--line); white-space: nowrap; }
    table.data td { padding: 9px 12px; border-bottom: 1px solid var(--line-soft); vertical-align: middle; }
    table.data tr:last-child td { border-bottom: 0; }
    table.data tbody tr:hover td { background: #fcfcfc; }
    table.kv th { width: 34%; }
    tr.row-link { cursor: pointer; }
    td.chev { width: 24px; color: #999; text-align: right; }

    /* ── Status pills, dots, chips ───────────────────── */
    .pill { display: inline-flex; align-items: center; gap: 5px; border-radius: 12px; padding: 1px 9px; font-size: .75rem; font-weight: 600;
      white-space: nowrap; background: var(--hover); color: #555; }
    .pill-green, .pill-ok { background: var(--green-bg); color: var(--green); }
    .pill-red, .pill-bad { background: var(--red-bg); color: var(--red); }
    .pill-amber, .pill-warn { background: var(--amber-bg); color: var(--amber); }
    .pill-orange { background: var(--orange-bg); color: var(--orange); }
    .pill-blue, .pill-info { background: var(--blue-bg); color: var(--info-blue); }
    .pill-neutral { background: var(--hover); color: #555; }
    .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; flex-shrink: 0; background: #999; }
    .dot.green { background: var(--green-bar); } .dot.red { background: var(--red); } .dot.amber { background: var(--amber-bar); }
    .chip { display: inline-flex; align-items: center; gap: 6px; border: 1px solid var(--line); border-radius: 12px; padding: 1px 10px;
      background: var(--surface); font-size: .78rem; color: var(--text); white-space: nowrap; }
    .perm { display: inline-block; font-size: .69rem; font-weight: 700; letter-spacing: .04em; text-transform: uppercase;
      background: var(--hover); color: #555; border-radius: 4px; padding: 3px 8px; margin: 0 4px 4px 0; }
    .ok { color: var(--green); } .bad { color: var(--red); } .warn { color: var(--amber); }

    /* ── Banners (alert strips) ──────────────────────── */
    .banner { display: flex; align-items: flex-start; gap: 10px; border: 1px solid; border-radius: var(--radius); padding: 10px 14px; margin-bottom: 16px; font-size: .86rem; }
    .banner i { margin-top: 1px; }
    .banner b { font-weight: 700; }
    .banner.bad { background: var(--red-bg); border-color: var(--red-line); color: #7a1a1a; } .banner.bad i { color: var(--red); }
    .banner.good { background: var(--green-bg); border-color: #b9dfc4; color: #14502a; } .banner.good i { color: var(--green); }
    .banner.wait { background: var(--amber-bg); border-color: var(--amber-line); color: #5a4300; } .banner.wait i { color: var(--amber); }

    /* ── Tab row ─────────────────────────────────────── */
    .tabs { display: flex; gap: 22px; border-bottom: 1px solid var(--line); margin: 0 calc(-1 * var(--gutter)) 18px; padding: 0 var(--gutter);
      overflow-x: auto; background: var(--surface); }
    .tab { display: inline-flex; align-items: center; gap: 6px; padding: 10px 0 8px; color: #555; font-size: .86rem;
      border-bottom: 3px solid transparent; white-space: nowrap; }
    .tab:hover { color: var(--ink); text-decoration: none; }
    .tab.active { color: var(--ink); font-weight: 600; border-bottom-color: var(--accent); }
    .tab-body { max-width: 960px; }

    /* ── Empty state ─────────────────────────────────── */
    .empty { text-align: center; padding: 32px 16px; color: var(--muted); }
    .empty > i { font-size: 1.8rem; color: #aaa; display: block; margin-bottom: 8px; }
    .empty h3 { color: var(--ink); margin-bottom: 4px; }
    .empty p { margin: 0 auto 12px; max-width: 420px; }

    /* ── Stepper (macro stepper), essentials, check rows, fix rows, bulk toolbar counter ── */
    .stepper-cap { font-size: .75rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); margin-bottom: 6px; }
    .stepper { list-style: none; display: flex; gap: 0; margin: 0 0 18px; padding: 0; border-bottom: 1px solid var(--line); overflow-x: auto; }
    .stepper-step { display: flex; align-items: center; gap: 8px; padding: 10px 18px 9px; margin-bottom: -1px; border-bottom: 3px solid transparent;
      color: var(--muted); white-space: nowrap; }
    .stepper-dot { width: 22px; height: 22px; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center;
      background: var(--line-soft); color: var(--muted); font-size: .72rem; font-weight: 700; flex: none; }
    .stepper-label { font-weight: 600; font-size: .86rem; }
    .stepper-step.active { color: var(--ink); border-bottom-color: var(--accent); }
    .stepper-step.active .stepper-dot { background: var(--accent); color: var(--ink); }
    .stepper-step.done { color: var(--ink); }
    .stepper-step.done .stepper-dot { background: var(--green); color: #fff; }

    details.essentials { padding: 0; }
    details.essentials > summary { display: flex; align-items: center; gap: 10px; padding: 12px 16px; cursor: pointer; list-style: none; }
    details.essentials > summary::-webkit-details-marker { display: none; }
    details.essentials > summary::before { content: "\\25B8"; color: #777; font-size: .8rem; }
    details.essentials[open] > summary::before { content: "\\25BE"; }
    .ess-title { font-family: var(--heading-font); font-weight: 700; color: var(--ink); font-size: .95rem; }
    details.essentials > summary .more { margin-left: auto; font-size: .78rem; font-weight: 400; }
    .ess-list { padding: 0 16px 14px; }

    .check-row, .fix-row { display: flex; align-items: center; gap: 12px; padding: 10px 14px; border-bottom: 1px solid var(--line-soft); background: var(--surface); }
    .check-row:last-child, .fix-row:last-child { border-bottom: 0; }
    .check-t, .fix-t { flex: 1; min-width: 0; }
    .check-title, .fix-title { font-weight: 600; color: var(--ink); font-size: .86rem; }
    .check-detail, .fix-detail { font-size: .8rem; color: var(--muted); overflow-wrap: anywhere; }
    .check-ic, .fix-ic { font-size: 1.05rem; flex: none; }
    .check-row.ok .check-ic { color: var(--green); } .check-row.bad .check-ic { color: var(--red); }
    .check-row.warn .check-ic, .check-row.wait .check-ic { color: var(--amber); } .check-row.none .check-ic { color: #aaa; }
    .fix-row.warn { background: var(--amber-bg); } .fix-row.warn .fix-ic { color: var(--amber); }
    .fix-row.bad { background: var(--red-bg); } .fix-row.bad .fix-ic { color: var(--red); }
    .fix-row.info { background: var(--blue-bg); } .fix-row.info .fix-ic { color: var(--info-blue); }
    .check-row form, .fix-row form { display: inline-flex; margin: 0; }
    .run-count { font-size: .78rem; color: var(--muted); padding: 0 8px; }
    th.sel, td.sel { width: 36px; padding-right: 0; }

    @media (max-width: 1000px) {
      .tiles, .grid-3 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .grid-2 { grid-template-columns: minmax(0, 1fr); }
      .form-grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
    @media (max-width: 720px) {
      .tiles, .grid-3, .kv-list { grid-template-columns: minmax(0, 1fr); }
      .form-grid, .form-grid-4 { grid-template-columns: minmax(0, 1fr); }
      /* Tables that are not inside a .tbl-wrap scroll inside their own box instead of the page. */
      table.data { display: block; overflow-x: auto; max-width: 100%; }
      .tbl-wrap table.data { display: table; }
    }
"""

register_base("components", CSS)
