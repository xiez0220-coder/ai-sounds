"""Serve the test-only Web Audio meter to Chrome's worklet loader on loopback.
Used by python -m tools.duplex_check. The launcher never imports this module.
Results go to the parent test process. No new API is installed in the product.
"""

from aisounds.gateway import STATIC
from aisounds.paths import REPO
from aisounds.server import main

if __name__ == "__main__":
    # Chrome's audio thread loads its own script outside Playwright page routes.
    STATIC["/lab-probe.js"] = str(REPO / "tools/echo_meter.js")
    main()
