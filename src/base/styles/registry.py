"""Stylesheet registry behind ``base.styles``. Kept apart from the package ``__init__`` so area
modules can import ``register`` without a circular import."""

from functools import lru_cache

_BASE: list[tuple[str, str]] = []
_AREAS: dict[str, str] = {}
_PAGE_AREAS: dict[str, list[str]] = {}


def register_base(name: str, css: str) -> None:
    """Shared layer (tokens, shell, components, overlays). Order of registration is cascade order."""
    _BASE.append((name, css))
    render_styles.cache_clear()


def register(area: str, css: str, pages: tuple[str, ...] = ()) -> None:
    """Register the stylesheet of one page area.

    ``pages`` are /manage page keys (``base.layout._NAV`` keys) or ``"public"``; every page
    rendered through the shell with such a key gets this area automatically. Areas that are not
    tied to a page key (account detail, dialogs) are requested with ``areas=(...)`` instead.
    """
    if area in _AREAS:
        raise ValueError(f"stylesheet area {area!r} registered twice")
    _AREAS[area] = css
    for key in pages:
        _PAGE_AREAS.setdefault(key, []).append(area)
    render_styles.cache_clear()


@lru_cache(maxsize=64)
def render_styles(page_key: str = "", areas: tuple[str, ...] = ()) -> str:
    """The <style> block for one page: shared layer first, then the page's areas, so an area
    can override a shared rule with the same specificity."""
    wanted = list(_PAGE_AREAS.get(page_key, []))
    wanted += [a for a in areas if a not in wanted]
    unknown = [a for a in wanted if a not in _AREAS]
    if unknown:
        raise KeyError(f"unknown stylesheet area(s): {', '.join(unknown)}")
    parts = [css for _name, css in _BASE] + [_AREAS[a] for a in wanted if _AREAS[a].strip()]
    return "<style>\n" + "\n".join(parts) + "\n</style>"
