"""Test the desktop commands without opening a user's browser or device.
python -m tools.launch_check. Creates a private summary and shuts down the test gateway.
"""

import asyncio
from datetime import datetime

from aisounds.engines import free_ports
from aisounds.launch import ensure
from aisounds.paths import CHECKS, save_json
from aisounds.server import state, stop_server
from tools.browser import browser_page


async def run():
    port = free_ports(1)[0]
    tag = datetime.now().strftime("launch-%Y%m%d-%H%M%S")
    print(tag, flush=True)
    phases = []
    pids = []
    try:
        async with browser_page() as page:
            # Two nearly simultaneous launches must converge on one instance.
            race = await asyncio.gather(ensure(2, port), ensure(2, port))
            assert race[0][2] == race[1][2] and race[0][1] != race[1][1]
            for phase in [2, 2, 1, 2, 1]:
                url, code, info = await ensure(phase, port)
                await page.goto("about:blank")
                await page.goto(url + "/#" + code)
                await page.wait_for_selector("#workspace:visible", timeout=6000)
                assert "#" not in page.url
                assert await page.locator("#reader").is_visible() == (phase == 1)
                assert await page.locator("#tabTalk").is_disabled() == (phase == 1)
                pids.append(info["pid"])
                phases.append(info["phase"])
                print("phase", phase, "pid", info["pid"], flush=True)
        assert pids[0] == pids[1] and len(set(pids)) == 4
    finally:
        await asyncio.to_thread(stop_server, port)
    assert not state(port)
    save_json(
        CHECKS / tag / "result.json",
        {
            "phases": phases,
            "pids": pids,
            "simultaneous": True,
            "stopped": True,
            "muted": True,
            "passed": True,
        },
    )


if __name__ == "__main__":
    asyncio.run(run())
