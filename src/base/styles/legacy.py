"""Rules for the page markup that existed before the redesign (dashboard widgets, integration detail
layout, re-provision picker, setup wizard, landing page), kept on the new tokens so pages that have not
been restyled yet still look right. A page area may override any of these in its own stylesheet; once no
template uses a rule it can be deleted from here."""

from .registry import register_base

CSS = """
    .page-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; flex-wrap: wrap; margin-bottom: 16px; }
    .eyebrow { font-size: .78rem; color: var(--muted); margin-bottom: 2px; }
    .back { font-size: .82rem; }

    /* Dashboard widgets. Run-bar colours: green ok, red failed, yellow running, orange slow, blue stalled. */
    .bars { display: flex; align-items: flex-end; gap: 3px; height: 120px; margin-top: 6px; }
    .bar { flex: 1; min-width: 6px; max-width: 28px; background: var(--green-bar); border-radius: 2px 2px 0 0; min-height: 3px; }
    .bar.failed { background: var(--red); }
    .bar.running { background: var(--amber-bar); }
    .bar.slow { background: var(--orange-bar); }
    .bar.stalled { background: var(--info-blue); }
    .bar-axis { display: flex; justify-content: space-between; font-size: .75rem; color: var(--muted); margin-top: 6px; }
    .legend { display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: .78rem; color: var(--muted); }
    .legend span::before { content: ""; display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 6px; background: var(--green-bar); }
    .legend span.l-failed::before { background: var(--red); }
    .legend span.l-running::before { background: var(--amber-bar); }
    .legend span.l-slow::before { background: var(--orange-bar); }
    .legend span.l-stalled::before { background: var(--info-blue); }
    .attn { display: flex; align-items: flex-start; gap: 10px; padding: 9px 0; border-bottom: 1px solid var(--line-soft); }
    .attn:last-child { border-bottom: 0; }
    .attn > i { font-size: 1rem; margin-top: 1px; }
    .attn .a-body { flex: 1; min-width: 0; }
    .attn .a-title { font-weight: 600; color: var(--ink); }
    .attn .a-sub { font-size: .8rem; color: var(--muted); overflow-wrap: anywhere; }
    .list-row { display: flex; justify-content: space-between; gap: 10px; padding: 8px 0; border-bottom: 1px solid var(--line-soft); font-size: .86rem; }
    .list-row:last-child { border-bottom: 0; }
    .dist { margin-bottom: 10px; }
    .dist-head { display: flex; justify-content: space-between; font-size: .82rem; }
    .dist-track { height: 6px; background: var(--hover); border-radius: 3px; margin-top: 4px; }
    .dist-fill { height: 100%; background: var(--accent); border-radius: 3px; }

    /* Essentials grids */
    .ess { display: grid; grid-template-columns: repeat(var(--cols, 3), minmax(0, 1fr)); gap: 0 24px; }
    .ess > div { padding: 8px 0; border-bottom: 1px solid var(--line-soft); min-width: 0; }
    .ess dt { font-size: .69rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); }
    .ess dd { margin: 2px 0 0; color: var(--ink); overflow-wrap: anywhere; }
    .band { border-bottom: 1px solid var(--line); margin: 0 calc(-1 * var(--gutter)) 16px; padding: 0 var(--gutter) 14px; }

    /* Re-provision picker */
    .picker { border: 1px solid var(--line); border-radius: var(--radius); max-width: 560px; background: var(--surface); }
    .picker-head { padding: 10px 14px; border-bottom: 1px solid var(--line); font-weight: 600; color: var(--ink);
      display: flex; justify-content: space-between; align-items: center; }
    .picker-body { max-height: 420px; overflow-y: auto; padding: 6px 0; }
    .picker-group { font-size: .69rem; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: var(--muted);
      margin: 8px 14px 4px; padding-left: 8px; border-left: 3px solid var(--accent); }
    .picker-row { display: flex; align-items: center; gap: 9px; padding: 5px 14px 5px 24px; cursor: pointer; }
    .picker-row:hover { background: #fffaf0; }
    .picker-row input { accent-color: var(--ink); }
    .segmented { display: inline-flex; border: 1px solid var(--line); border-radius: var(--radius-sm); overflow: hidden; margin-bottom: 12px; background: var(--surface); }
    .segmented label { padding: 6px 12px; font-size: .82rem; cursor: pointer; }
    .segmented input { position: absolute; opacity: 0; width: 0; height: 0; }
    .segmented label:has(input:checked) { background: var(--active-bg); color: var(--active-text); font-weight: 600; }
    .segmented label:has(input:focus-visible) { outline: 2px solid var(--focus); outline-offset: -2px; }
    .preview-list { max-height: 260px; overflow-y: auto; border: 1px solid var(--line); border-radius: var(--radius-sm); }
    .preview-list div { display: flex; justify-content: space-between; gap: 10px; padding: 6px 10px; border-bottom: 1px solid var(--line-soft); font-size: .84rem; }

    /* Integration detail: header + horizontal tabs (tab row itself lives in components) */
    .detail-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap;
      border-bottom: 1px solid var(--line); margin: 0 calc(-1 * var(--gutter)); padding: 6px var(--gutter) 0; background: var(--surface); }
    .detail-head h1 { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 1.45rem; margin-top: 4px; }
    .detail-sub { font-size: .8rem; color: var(--muted); margin: 2px 0 12px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }

    /* Integration detail (legacy list / detail-menu / content) */
    .detail { display: flex; flex: 1; min-width: 0; }
    .d-list { width: 188px; flex-shrink: 0; border-right: 1px solid var(--line); background: var(--surface);
      position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h)); overflow-y: auto; }
    .d-list-head { padding: 12px 14px 8px; border-bottom: 1px solid var(--line); }
    .d-list-head h3 { font-size: .88rem; margin-top: 4px; }
    .d-item { display: flex; align-items: center; gap: 8px; padding: 7px 14px; color: var(--text); font-size: .84rem; border-bottom: 1px solid var(--line-soft); }
    .d-item:hover { background: var(--hover); text-decoration: none; }
    .d-item.active { background: var(--active-bg); color: var(--active-text); font-weight: 600; }
    .d-item span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .d-menu { width: 150px; flex-shrink: 0; border-right: 1px solid var(--line); background: var(--surface);
      position: sticky; top: var(--topbar-h); height: calc(100vh - var(--topbar-h)); }
    .d-menu-head { padding: 12px 12px 8px; border-bottom: 1px solid var(--line); }
    .d-menu-head b { display: block; color: var(--ink); font-size: .86rem; overflow-wrap: anywhere; }
    .d-tab { display: flex; align-items: center; gap: 8px; padding: 7px 12px; font-size: .84rem; color: var(--text); border-left: 3px solid transparent; }
    .d-tab i { color: #777; }
    .d-tab:hover { background: var(--hover); text-decoration: none; }
    .d-tab.active { background: var(--active-bg); color: var(--active-text); border-left-color: var(--active-bar); font-weight: 600; }
    .d-tab.active i { color: var(--active-text); }
    .d-content { flex: 1; min-width: 0; }
    .d-title { padding: 12px 20px; border-bottom: 1px solid var(--line); display: flex; justify-content: space-between; align-items: flex-end; gap: 12px; flex-wrap: wrap; }
    .crumb { font-size: .78rem; color: var(--muted); }
    .d-title h1 { display: flex; align-items: center; gap: 10px; font-size: 1.35rem; flex-wrap: wrap; }
    .d-body { padding: 16px 20px 40px; }
    .d-body h2 { margin-bottom: 8px; }
    .d-section { margin-top: 20px; }
    .checks .check-row { display: flex; align-items: center; gap: 10px; padding: 8px 0; border-bottom: 1px solid var(--line-soft); }
    .checks .check-row i { font-size: 1rem; }
    .checks .check-row .c-label { flex: 1; color: var(--ink); }
    .checks .check-row .c-value { color: var(--muted); font-size: .82rem; text-align: right; overflow-wrap: anywhere; }
    .codebox { position: relative; background: #f6f6f6; border: 1px solid var(--line); border-radius: var(--radius); }
    .codebox textarea { width: 100%; border: 0; background: transparent; font-family: var(--mono); font-size: .76rem; padding: 12px 14px; resize: vertical; color: #333; }
    .codebox .btn { position: absolute; top: 8px; right: 8px; }

    /* Setup / public shell */
    .setup-main { max-width: 600px; margin: 0 auto; padding: calc(var(--topbar-h) + 32px) 16px 48px; }
    .setup-main h1 { margin: 6px 0 14px; }
    .setup-main .card { padding: 20px 22px; }
    .setup-main .card p:first-child { margin-top: 0; }
    .setup-main .btn { margin-top: 10px; }
    .docs-list { padding-left: 1.2rem; line-height: 1.8; }
    .org-dropdown { border: 1px solid var(--line); border-radius: var(--radius); padding: .5rem .9rem; margin: 1rem 0; background: var(--surface); }
    .org-dropdown summary { cursor: pointer; font-weight: 600; color: var(--ink); }
    .org-dropdown li { padding: .3rem 0; }
    .wizard { display: flex; align-items: center; margin-bottom: 18px; }
    .wizard-step { display: flex; align-items: center; gap: 8px; color: #767676; }
    .wizard-step .dot { width: 24px; height: 24px; border-radius: 50%; border: 1.5px solid #bbb; background: var(--surface);
      display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: .76rem; color: #767676; }
    .wizard-step .label { font-weight: 600; font-size: .86rem; white-space: nowrap; }
    .wizard-step.done, .wizard-step.active { color: var(--ink); }
    .wizard-step.done .dot { background: var(--ink); border-color: var(--ink); color: #fff; }
    .wizard-step.active .dot { background: var(--accent); border-color: var(--accent); color: var(--ink); }
    .wizard-line { flex: 1; height: 1.5px; background: var(--line); margin: 0 10px; min-width: 20px; }
    .wizard-line.done { background: var(--ink); }

    /* Landing */
    .hero { background: #1f1f1f; color: #e8e8e8; }
    .wrap { max-width: 1040px; margin: 0 auto; padding: 0 24px; }
    .l-nav { display: flex; align-items: center; gap: 22px; height: 64px; }
    .l-nav .brand { font-size: 1.15rem; }
    .l-nav a.navlink { color: #cfcfcf; font-size: .86rem; }
    .l-nav .btn-signin { margin-left: auto; border: 1px solid var(--accent); color: #fff; background: transparent; }
    .l-nav .btn-signin:hover { background: rgba(255,196,81,.12); }
    .hero-grid { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); gap: 48px; align-items: center; padding: 56px 0 72px; }
    .kicker { color: var(--accent); font-size: .72rem; font-weight: 700; letter-spacing: .12em; text-transform: uppercase; }
    .hero h1 { color: #fff; font-size: 2.9rem; font-weight: 800; line-height: 1.08; margin: 12px 0 18px; }
    .hero h1 em { font-style: normal; color: var(--accent); }
    .hero p.lead { color: #bdbdbd; font-size: 1.02rem; max-width: 470px; margin: 0 0 24px; }
    .hero .btn-dark { background: transparent; border: 1px solid #666; color: #fff; }
    .hero .btn-dark:hover { background: rgba(255,255,255,.06); }
    .logpanel { background: #161616; border: 1px solid #343434; border-radius: var(--radius); font-family: var(--mono); font-size: .76rem; }
    .logpanel-head { display: flex; justify-content: space-between; align-items: center; padding: 9px 12px; border-bottom: 1px solid #2e2e2e; color: #aaa; }
    .logpanel-body { padding: 8px 12px 12px; }
    .logline { display: flex; gap: 10px; padding: 3px 0; white-space: nowrap; overflow: hidden; }
    .logline .t { color: #888; } .logline .k { color: var(--accent); } .logline .k.ok { color: #6cc57d; }
    .logline .v { color: #e0e0e0; overflow: hidden; text-overflow: ellipsis; }
    .how { padding: 56px 0; }
    .how h2 { font-size: 1.7rem; margin: 6px 0 24px; }
    .steps { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
    .step { border: 1px solid var(--line); border-radius: var(--radius); padding: 18px; background: var(--surface); }
    .step-num { font-family: var(--heading-font); color: var(--accent-dark); font-weight: 800; font-size: 1.3rem; display: flex; align-items: center; gap: 8px; }
    .step-num i { color: var(--ink); font-size: 1rem; }
    .step h3 { margin: 10px 0 6px; }
    .step p { margin: 0; color: var(--muted); font-size: .86rem; }
    .l-foot { border-top: 1px solid var(--line); padding: 14px 0; font-size: .8rem; color: var(--muted); }
    .l-foot .wrap { display: flex; justify-content: space-between; }

    @media (max-width: 1000px) {
      .grid-2, .hero-grid, .steps { grid-template-columns: minmax(0, 1fr); }
      .ess { --cols: 2 !important; }
      .d-list { width: 150px; }
      .d-menu { width: 128px; }
    }
    @media (max-width: 720px) {
      .d-list { display: none; }
      .ess { --cols: 1 !important; }
      .hero h1 { font-size: 2.1rem; }
      .hero-grid { padding: 32px 0 40px; gap: 28px; }
      .wrap { padding: 0 16px; }
      .l-foot .wrap { flex-direction: column; gap: 4px; }
    }
"""

register_base("legacy", CSS)
