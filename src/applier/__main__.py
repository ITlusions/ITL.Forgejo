"""Entry point of the CronJob: `python -m applier`."""

from __future__ import annotations

import logging
import os
import sys

from .controller import Config, Controller
from .kube_io import RealKube
from .talos import Talos, subprocess_runner


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("applier")
    config = Config.from_env()
    if not config.nodes:
        log.error("TALOS_NODES is empty, nothing to observe")
        return 2
    namespace = os.environ.get("CLUSTER_TRUST_NAMESPACE", "")
    configmap = os.environ.get("CLUSTER_TRUST_OBSERVED_CONFIGMAP", "")
    if not namespace or not configmap:
        log.error("CLUSTER_TRUST_NAMESPACE and CLUSTER_TRUST_OBSERVED_CONFIGMAP are required")
        return 2
    log.info("applier starting in %s mode for %d node(s)", config.mode, len(config.nodes))
    talos = Talos(subprocess_runner, binary=os.environ.get("TALOSCTL", "talosctl"))
    try:
        return Controller(RealKube(namespace, configmap), talos, config).run()
    except Exception as exc:  # noqa: BLE001 - last resort; log the type only, a message could quote config content
        log.error("applier run failed: %s", type(exc).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
