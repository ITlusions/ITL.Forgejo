from flask import Blueprint

from base.views import public

bp = Blueprint("public", __name__)

bp.add_url_rule("/healthz", view_func=public.healthz)
bp.add_url_rule("/version", view_func=public.version)
bp.add_url_rule("/metrics", view_func=public.metrics_page)
bp.add_url_rule("/favicon.png", view_func=public.favicon)
bp.add_url_rule("/favicon.ico", endpoint="favicon_ico", view_func=public.favicon)
bp.add_url_rule("/", view_func=public.root)
bp.add_url_rule("/login-redirect", view_func=public.login_redirect)
bp.add_url_rule("/manifest.webmanifest", endpoint="pwa_manifest", view_func=lambda: public.pwa_file("/manifest.webmanifest"))
for _name in ("pwa-icon-192.png", "pwa-icon-512.png", "pwa-icon-maskable-512.png"):
    bp.add_url_rule(
        f"/{_name}", endpoint="pwa_" + _name.replace(".", "_").replace("-", "_"), view_func=lambda path=f"/{_name}": public.pwa_file(path)
    )

# Every unknown path, and every known path hit with the wrong
# method, with the same plain 404.
bp.app_errorhandler(404)(public.not_found)
bp.app_errorhandler(405)(public.not_found)



