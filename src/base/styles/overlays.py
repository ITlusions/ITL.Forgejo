"""Overlays: native dialogs (modal, flyout, search palette), the notifications popover and the autocomplete list.

Dialogs and flyouts are <dialog> elements opened with ``data-open="<id>"`` and closed with ``data-close``
(wired in layout._SHELL_JS), so the backdrop doubles as the design's scrim and focus is trapped by the browser.
"""

from .registry import register_base

CSS = """
    dialog { color: var(--text); }
    dialog::backdrop { background: rgba(0,0,0,.4); }

    /* Centred dialog (design: Dialog-Delete-integrations, Dialog-Search) */
    dialog.modal { border: 0; border-radius: 10px; padding: 0; width: min(500px, calc(100vw - 32px)); max-height: min(600px, calc(100vh - 32px));
      box-shadow: 0 12px 40px rgba(0,0,0,.3); overflow: visible; background: var(--surface); }
    .modal-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 20px 20px 0; }
    .modal-head h2, .modal-head h3 { font-size: 1.12rem; display: flex; align-items: center; gap: 8px; }
    .modal-head h2 i, .modal-head h3 i { color: var(--red); }
    .modal-body { padding: 10px 20px 4px; }
    .modal-body p:first-child { margin-top: 0; }
    .modal-body .note, .modal .note { font-size: .84rem; color: var(--muted); }
    .modal-foot { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 8px; padding: 12px 20px 20px; }
    .modal .x, .fly-x { background: none; border: 0; font-size: 1.05rem; cursor: pointer; color: #555; width: 32px; height: 32px;
      border-radius: var(--radius-sm); display: inline-flex; align-items: center; justify-content: center; }
    .modal .x:hover, .fly-x:hover { background: var(--hover); }
    .modal .danger-note { background: var(--red-bg); color: #7a1a1a; border-radius: var(--radius-sm); padding: 9px 11px; font-size: .84rem; }
    .modal > form { margin: 0; }

    /* Right-hand flyout (design: Flyout-Add-manager, Flyout-Re-provision) */
    dialog.flyout { position: fixed; inset: var(--topbar-h) 0 0 auto; margin: 0; width: min(500px, 100vw); max-width: 100vw;
      height: calc(100vh - var(--topbar-h)); max-height: none; border: 0; border-left: 1px solid var(--line); padding: 0;
      background: var(--surface); box-shadow: -8px 0 24px rgba(0,0,0,.15); }
    dialog.flyout[open] { display: flex; flex-direction: column; }
    dialog.flyout > form { display: flex; flex-direction: column; flex: 1; min-height: 0; margin: 0; }
    .fly-h { display: flex; align-items: center; gap: 8px; padding: 12px 16px; border-bottom: 1px solid var(--line); }
    .fly-h h2 { font-size: 1.05rem; flex: 1; }
    .fly-b { flex: 1; overflow: auto; padding: 16px; display: flex; flex-direction: column; gap: 14px; }
    .fly-f { padding: 10px 16px; border-top: 1px solid var(--line); display: flex; gap: 8px; background: var(--surface); flex-wrap: wrap; }

    /* Search palette (Ctrl K) */
    dialog.palette { width: min(500px, calc(100vw - 32px)); margin-top: 150px; padding: 20px; max-height: 600px; overflow: auto; }
    .palette input { width: 100%; border: 1px solid #bbb; border-radius: var(--radius-sm); padding: 0 10px; font-size: .9rem; }
    .pal-list { max-height: 360px; overflow-y: auto; padding: 6px 0 0; }
    .pal-group { font-size: .69rem; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); padding: 8px 6px 4px; }
    .pal-item { display: flex; align-items: center; gap: 10px; padding: 8px 6px; border-radius: var(--radius-sm); color: #333; font-size: .88rem; }
    .pal-item i { width: 16px; text-align: center; color: #777; }
    .pal-item .sub { margin-left: auto; color: var(--muted); font-size: .76rem; }
    .pal-chip { margin-left: auto; font-size: .66rem; font-weight: 700; letter-spacing: .04em; text-transform: uppercase; color: var(--muted);
      border: 1px solid var(--line); border-radius: 10px; padding: 0 7px; background: var(--surface); }
    .pal-item .sub + .pal-chip { margin-left: 8px; }
    .pal-item.sel, .pal-item:hover { background: var(--active-bg); color: var(--active-text); text-decoration: none; }
    .pal-item.sel i, .pal-item:hover i { color: var(--active-text); }

    /* Notifications popover (design: Popover-Notifications) */
    .popover, .notif { position: absolute; top: calc(var(--topbar-h) + 4px); right: 10px; width: min(360px, calc(100vw - 20px)); background: var(--surface);
      color: var(--text); border: 1px solid var(--line); border-radius: 10px; box-shadow: 0 12px 32px rgba(0,0,0,.25); z-index: 120; overflow: hidden; }
    .popover[hidden], .notif[hidden] { display: none; }
    .notif-head { padding: 10px 14px; border-bottom: 1px solid var(--line-soft); font-weight: 700; color: var(--ink); }
    .notif a { display: flex; gap: 10px; padding: 10px 14px; color: inherit; border-bottom: 1px solid var(--line-soft); font-size: .84rem; }
    .notif a:last-child { border-bottom: 0; }
    .notif a:hover { background: var(--hover); text-decoration: none; }
    .notif .n-sub { font-size: .8rem; color: var(--muted); }
    .notif .n-when { font-size: .72rem; color: var(--muted); margin-top: 2px; }

    /* Autocomplete list under an input */
    .ac-wrap { position: relative; }
    .ac-list { position: absolute; left: 0; right: 0; top: calc(100% + 4px); background: var(--surface); border: 1px solid var(--line);
      border-radius: var(--radius-sm); box-shadow: 0 10px 28px rgba(0,0,0,.14); max-height: 260px; overflow-y: auto; z-index: 5; }
    .ac-item { display: flex; align-items: center; gap: 9px; padding: 7px 10px; cursor: pointer; color: var(--text); font-size: .86rem; }
    .ac-item img { width: 22px; height: 22px; border-radius: 50%; }
    .ac-item i { width: 22px; text-align: center; color: #777; }
    .ac-item .sub { margin-left: auto; color: var(--muted); font-size: .76rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 55%; }
    .ac-item.sel { background: var(--active-bg); color: var(--active-text); }
    .ac-item.disabled { opacity: .5; cursor: default; }
    .ac-empty { padding: 9px 10px; color: var(--muted); font-size: .82rem; }
"""

register_base("overlays", CSS)
