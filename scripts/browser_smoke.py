#!/usr/bin/env python3
from __future__ import annotations

import shutil
import sys
from urllib.parse import urljoin

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:4173/"
ROUTES = {
    "index.html": "Field-Operated AI, Bounded at the Device",
    "whitepaper.html": "Myosotis Design Summary",
    "threat-model.html": "Myosotis Threat Model",
}


def driver(width: int, height: int):
    chromium = shutil.which("chromium")
    chromedriver = shutil.which("chromedriver")
    assert chromium, "flake-provided chromium is not on PATH"
    assert chromedriver, "flake-provided chromedriver is not on PATH"

    options = Options()
    options.binary_location = chromium
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--force-prefers-reduced-motion=reduce")
    options.add_argument(f"--window-size={width},{height}")
    options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    return webdriver.Chrome(
        service=Service(executable_path=chromedriver),
        options=options,
    )


def check_route(browser, route: str, expected_heading: str, scheme: str, width: int) -> None:
    browser.get(urljoin(BASE, route))
    heading = browser.find_element("css selector", "h1")
    assert expected_heading in heading.text.replace("\n", " "), (route, heading.text)
    assert browser.find_element("css selector", "main#main-content").is_displayed()

    contained = browser.execute_script(
        "return document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert contained, f"{route} overflows the viewport"

    # The layout viewport includes the scrollbar; the separate overflow check
    # uses clientWidth to measure the actual available content area.
    actual_width = browser.execute_script("return window.innerWidth")
    assert actual_width == width, (route, actual_width, width)

    theme = browser.execute_script(
        "return [matchMedia('(prefers-color-scheme: dark)').matches,"
        "getComputedStyle(document.documentElement).backgroundColor,"
        "document.scripts.length, document.styleSheets.length]"
    )
    expected_canvas = "rgb(17, 17, 17)" if scheme == "dark" else "rgb(255, 255, 255)"
    assert theme == [scheme == "dark", expected_canvas, 0, 2], (route, scheme, theme)

    reduced = browser.execute_script(
        "return window.matchMedia('(prefers-reduced-motion: reduce)').matches"
    )
    assert reduced, f"{route} did not observe reduced-motion browser preference"

    browser.find_element("tag name", "body").send_keys(Keys.TAB)
    active = browser.switch_to.active_element
    assert "skip-link" in (active.get_attribute("class") or "").split(), (
        route,
        active.get_attribute("outerHTML"),
    )
    outline = browser.execute_script(
        "const s=getComputedStyle(arguments[0]); return [s.outlineStyle,s.outlineWidth,s.transform];",
        active,
    )
    assert outline[0] != "none" and float(outline[1].replace("px", "")) >= 2, (route, outline)

    active.send_keys(Keys.ENTER)
    WebDriverWait(browser, 5).until(lambda b: b.current_url.endswith("#main-content"))

    severe = [
        item
        for item in browser.get_log("browser")
        if item.get("level") == "SEVERE"
    ]
    assert not severe, f"{route} browser errors: {severe}"


for scheme in ("light", "dark"):
    for width, height in ((1280, 900), (320, 800)):
        with driver(width, height) as browser:
            browser.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": height, "deviceScaleFactor": 1, "mobile": False,
            })
            browser.execute_cdp_cmd("Emulation.setEmulatedMedia", {
                "features": [
                    {"name": "prefers-color-scheme", "value": scheme},
                    {"name": "prefers-reduced-motion", "value": "reduce"},
                ],
            })
            for route, heading in ROUTES.items():
                check_route(browser, route, heading, scheme, width)

print("browser smoke passed")
