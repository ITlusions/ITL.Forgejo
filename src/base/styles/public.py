"""Stylesheet for the 'public' area: landing page, sign-in redirect and the setup wizard.

The wizard markup comes from layout._wizard_html (.wizard / .wizard-step / .wizard-line), which belongs to the
shell, so it is restyled here as the design's step tab row instead of being rewritten.
"""

from .registry import register

CSS = """
    /* ── Landing ── */
    .hero { background: var(--header-bg); color: #e8e8e8; }
    .hero .brand-dot { color: var(--accent); }
    .l-nav .btn-signin { border-color: var(--accent); }
    .hero-grid { padding: 64px 0 80px; gap: 48px; }
    .kicker { letter-spacing: .1em; }
    .kicker-dim { color: var(--muted); }
    .hero h1 { font-size: clamp(2rem, 6vw, 3.1rem); font-weight: 700; line-height: 1.08; }
    .hero p.lead { color: #bbb; font-size: 1.05rem; line-height: 1.65; max-width: 520px; }
    .hero .actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .hero .btn-dark { border-color: var(--accent); color: #fff; }
    .hero .btn-dark:hover { background: rgba(255,196,81,.12); }
    .logpanel { background: #222; border: 1px solid #333; border-radius: 12px; }
    .logpanel-head { border-bottom-color: #333; }
    .logpanel-body { overflow-x: auto; }
    .logline .t { color: #9a9a9a; }
    .how { padding: 56px 0; }
    .steps-next { margin-top: 16px; }
    .steps.steps-4 { grid-template-columns: repeat(4, minmax(0, 1fr)); }
    @media (max-width: 1000px) { .steps.steps-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
    @media (max-width: 720px) { .steps.steps-4 { grid-template-columns: minmax(0, 1fr); } }
    .step-num { color: #8a6100; }
    .l-foot .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: #9a9a9a; margin-right: 4px; }
    .l-foot .dot.green { background: var(--green); }
    .l-foot .dot.amber { background: var(--amber-bar); }

    /* ── Sign-in redirect ── */
    .signin { display: flex; justify-content: center; padding: 48px 0 24px; }
    .signin-card.card { max-width: 440px; width: 100%; text-align: center; display: flex; flex-direction: column;
      gap: 12px; align-items: center; padding: 24px 16px; }
    .signin-card h1 { font-size: 1.25rem; margin: 0; }
    .signin-card p { margin: 0; }
    .signin-card .btn { margin-top: 0; }
    .spin { display: inline-block; width: 18px; height: 18px; border: 2px solid #ccc; border-top-color: var(--ink);
      border-radius: 50%; animation: pub-spin .8s linear infinite; }
    @keyframes pub-spin { to { transform: rotate(360deg); } }
    @media (prefers-reduced-motion: reduce) { .spin { animation: none; } }

    /* ── Setup wizard ── */
    .setup-main { max-width: 920px; }
    .setup-main .titlebar { margin-bottom: 8px; }
    .wizard { margin: 0 0 18px; border-bottom: 1px solid var(--line); overflow-x: auto; }
    .wizard-step { padding: 12px 18px 10px; border-bottom: 3px solid transparent; margin-bottom: -1px; color: var(--muted); }
    .wizard-step.active { border-bottom-color: var(--accent); color: var(--ink); }
    .wizard-step .dot { width: 22px; height: 22px; border: 0; background: var(--line-soft); color: var(--muted); }
    .wizard-step.done .dot { background: var(--green); color: #fff; }
    .wizard-step.active .dot { background: var(--accent); color: var(--ink); }
    .wizard-line { display: none; }
    .wbody { display: flex; flex-direction: column; gap: 16px; }
    .wbody .card + .card { margin-top: 0; }
    .wbody .card h2 { margin-bottom: 10px; }
    .wbody .card h3 { margin: 18px 0 6px; font-size: .95rem; }
    .wbody .card p:first-child { margin-top: 0; }
    .wbody .btn { margin-top: 0; }
    .wbody .chips { display: flex; flex-wrap: wrap; gap: 6px; }
    .wbody .banner { margin-bottom: 0; }
    .wbar { display: flex; flex-wrap: wrap; gap: 8px; padding-top: 4px; }
    .note-box { background: var(--amber-bg); border: 1px solid var(--amber-line); border-radius: var(--radius); padding: .8rem 1rem; color: #5a4300; }
    .manifest { margin: 0 0 14px; }
    .manifest summary, .import summary { cursor: pointer; font-weight: 700; color: var(--ink); }
    .json { background: var(--ink); color: #e8e8e8; padding: 12px; border-radius: var(--radius); overflow: auto; max-height: 260px;
      font: 12px/1.5 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; margin: 8px 0 0; }
    .import > p { margin: 10px 0 0; }
    .fgrid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; margin: 14px 0; }
    .fgrid .field { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
    .fgrid .field.wide { grid-column: 1 / -1; }
    .fgrid label { font-weight: 600; color: var(--ink); font-size: .84rem; }
    .fgrid input[type=text], .fgrid textarea { width: 100%; }
    .fgrid textarea { font-family: var(--mono); font-size: .78rem; }
    .keybox { background: var(--canvas); border: 1px solid var(--line-soft); border-radius: var(--radius-sm); padding: 4px 14px 10px; margin-top: 12px; }
    .keybox h3 { margin-top: 10px; }
    .fallback { margin: 4px 0 14px; }
    .fallback summary { cursor: pointer; color: var(--muted); font-weight: 600; font-size: .86rem; }
    .fallback .note-box { margin: 10px 0; }
    .wbody .docs-list li { margin-bottom: 6px; }
    .org-dropdown { background: var(--canvas); }
    .org-dropdown ul { margin: .4rem 0 0; }
    .org-dropdown li { border-bottom: 1px solid var(--line-soft); }
    .org-dropdown li:last-child { border-bottom: 0; }
    @media (max-width: 720px) {
      .hero-grid { padding: 32px 0 40px; gap: 28px; }
      .fgrid { grid-template-columns: minmax(0, 1fr); }
      .wizard-step { padding: 10px 12px 8px; }
    }
"""

register("public", CSS, pages=("public",))
