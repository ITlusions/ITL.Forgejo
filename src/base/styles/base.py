"""Design tokens, reset and typography. Every other stylesheet reads these custom properties."""

from .registry import register_base

CSS = """
    :root {
      --font: "Segoe UI", Roboto, system-ui, -apple-system, sans-serif;
      --heading-font: "Raleway", "Segoe UI", Roboto, sans-serif;
      --mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Consolas, monospace;
      /* surfaces and text */
      --canvas: #fafafa; --surface: #ffffff; --ink: #151515; --text: #444444; --muted: #666666;
      --line: #dddddd; --line-soft: #eeeeee; --hover: #f2f2f2; --sidebar-bg: #ffffff;
      /* brand */
      --accent: #ffc451; --accent-dark: #f0ad1f; --header-bg: #151515; --header-input: #2d2d2d; --header-line: #3a3a3a;
      --link: #2563eb; --focus: #2563eb;
      /* navigation active state */
      --active-bg: #ffe0d0; --active-text: #b52d00; --active-bar: #d63600;
      /* status colours: text on tinted background, plus the solid bar colour */
      --green: #1a7f37; --green-bg: #e6f4ea; --green-bar: #1a7f37;
      --red: #c62828; --red-bg: #fde8e8; --red-line: #f5c2c2;
      --amber: #9a6700; --amber-bg: #fff3d6; --amber-line: #f0d9a0; --amber-bar: #f2b705;
      --orange: #a14f00; --orange-bg: #fff0e0; --orange-bar: #e8710a;
      --info-blue: #1d4ed8; --blue-bg: #eaf1ff;
      /* geometry */
      --topbar-h: 48px; --sidebar-w: 244px; --sidebar-w-min: 56px; --control-h: 34px;
      --radius: 8px; --radius-sm: 6px; --gutter: 24px;
    }
    * { box-sizing: border-box; }
    html, body { margin: 0; }
    body { font-family: var(--font); color: var(--text); background: var(--canvas); font-size: 14px; line-height: 1.5; }
    a { color: var(--link); text-decoration: none; }
    a:hover { text-decoration: underline; }
    :focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
    h1, h2, h3 { font-family: var(--heading-font); color: var(--ink); margin: 0; }
    h1 { font-size: 1.5rem; font-weight: 700; line-height: 1.2; }
    h2 { font-size: 1.1rem; font-weight: 700; }
    h3 { font-size: 1rem; font-weight: 700; }
    code, .code { font-family: var(--mono); font-size: .78rem; background: #f0f0f0; color: #333; padding: .1rem .4rem; border-radius: 4px; }
    .muted { color: var(--muted); }
    .small { font-size: .82rem; }
    .mono { font-family: var(--mono); }
    .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
    ol { padding-left: 1.2rem; line-height: 1.7; }
"""

register_base("base", CSS)
