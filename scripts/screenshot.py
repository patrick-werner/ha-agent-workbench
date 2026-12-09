#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright>=1.47"]
# ///
"""Screenshot of a Home Assistant dashboard in headless Chrome, to check a dashboard change visually.

Uses the installed Google Chrome (no browser download). Signs in with a long-lived access token
(HA profile, Security tab). The token never goes into the project. Sources, in this order:
  HA_TOKEN             the token itself, e.g. injected by `op run`
  HA_TOKEN_FILE        a .env-style file containing HA_TOKEN=...
  macOS keychain       generic password with service name token_keychain_service from
                       .ha-workbench.toml (default ha-workbench-token). Create it once in a terminal:
                       security add-generic-password -s ha-workbench-token -a "$USER" -w
  HA_TOKEN_OP          a 1Password secret reference, read with `op read`
Base URL: HA_URL, else ha_url from .ha-workbench.toml, else http://homeassistant.local:8123

    ha-wb screenshot dashboard-garden
    ha-wb screenshot dashboard-garden --view garden --mobile --dark
    ha-wb screenshot dashboard-garden --view garden --element "hui-card >> nth=2"
Prints the path of the PNG. Output folder: screenshot_dir, HA_SCREENSHOT_DIR or ~/.cache/ha-workbench/screenshots
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import wbconfig  # noqa: E402


def token(cfg: wbconfig.Config | None) -> str:
    if os.environ.get("HA_TOKEN"):
        return os.environ["HA_TOKEN"]
    env_file = os.environ.get("HA_TOKEN_FILE")
    if env_file and Path(env_file).exists():
        for line in Path(env_file).read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "HA_TOKEN" and value.strip():
                return value.strip().strip('"').strip("'")
    service = cfg.token_keychain_service if cfg else "ha-workbench-token"
    if shutil.which("security"):
        try:
            kc = subprocess.run(["security", "find-generic-password", "-s", service, "-w"], capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=15)
            if kc.returncode == 0 and kc.stdout.strip():
                return kc.stdout.strip()
        except subprocess.TimeoutExpired:
            pass
    ref = os.environ.get("HA_TOKEN_OP")
    if ref:
        r = subprocess.run(["op", "read", ref], capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit(f"op read failed: {r.stderr.strip()[:200]}")
        return r.stdout.strip()
    sys.exit(f"No token: set HA_TOKEN or HA_TOKEN_FILE, create keychain item '{service}', or set HA_TOKEN_OP.")


SIZES = {"phone": 390, "tablet": 820, "desktop": 1400}
SETUP = """token (long-lived access token: HA profile, tab Security), first found wins:
  HA_TOKEN        the token itself, on any system
  HA_TOKEN_FILE   a file with the line HA_TOKEN=...
  macOS keychain  service name token_keychain_service (default ha-workbench-token):
                  security add-generic-password -s ha-workbench-token -a "$USER" -w
  HA_TOKEN_OP     a 1Password secret reference such as op://<vault>/<item>/<field>, read with `op read`
browser: the installed Google Chrome; without it Playwright's Chromium, installed once with
  uv run --with playwright playwright install chromium
Home Assistant URL: HA_URL, ha_url in .ha-workbench.toml, else http://homeassistant.local:8123"""


def sheet(browser, shots: list[tuple[str, int, Path]], out: Path, dark: bool) -> None:
    """Captioned PNGs side by side on one page, captured as one PNG."""
    bg = "#111" if dark else "#f2f2f2"
    cells = "".join(f'<figure><figcaption>{label}</figcaption><img src="data:image/png;base64,'
                    f'{base64.b64encode(p.read_bytes()).decode()}" style="width:{w}px"></figure>' for label, w, p in shots)
    page = browser.new_context(viewport={"width": sum(w for _, w, _ in shots) + 40 * len(shots), "height": 400}).new_page()
    page.set_content(f"<html><body style='margin:0;display:flex;gap:40px;align-items:flex-start;background:{bg};"
                     f"font:16px sans-serif;color:#888'>{cells}</body></html>")
    page.screenshot(path=str(out), full_page=True)


def png_width(p: Path) -> int:
    data = p.read_bytes()[16:24]  # IHDR: width, height as big-endian 32 bit
    return int.from_bytes(data[:4], "big")


def compose(pngs: list[Path], labels: list[str], out: Path, dark: bool) -> None:
    for p in pngs:
        if not p.exists():
            sys.exit(f"No such file: {p}")
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome", headless=True)
        except PlaywrightError:
            browser = pw.chromium.launch(headless=True)
        sheet(browser, [(labels[i] if i < len(labels) else p.stem, png_width(p), p) for i, p in enumerate(pngs)], out, dark)
        browser.close()
    print(out)


def main() -> None:
    ap = argparse.ArgumentParser(prog="ha-wb screenshot", description="Screenshot of an HA dashboard", epilog=SETUP,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url_path", nargs="?", help="dashboard URL path, e.g. dashboard-garden")
    ap.add_argument("--compose", nargs="+", metavar="PNG", help="put existing PNGs side by side instead (with --out)")
    ap.add_argument("--labels", default="", help="captions for --compose, comma-separated")
    ap.add_argument("--out", help="output file for --compose")
    ap.add_argument("--view", default="", help="view path")
    ap.add_argument("--mobile", action="store_true", help="phone width 390 px, scale 2")
    ap.add_argument("--width", type=int, default=1400)
    ap.add_argument("--height", type=int, default=2200, help="HA scrolls inside the page, so be generous")
    ap.add_argument("--wait", type=float, default=5.0, help="seconds for charts and images to load")
    ap.add_argument("--hash", default="", help="open a pop-up by URL hash, e.g. kitchen for #kitchen")
    ap.add_argument("--dark", action="store_true", help="emulate dark color scheme")
    ap.add_argument("--scale", type=float, default=None, help="device scale factor (default 2 with --mobile, else 1)")
    ap.add_argument("--click", default="", help="tap after load: x,y in CSS pixels or a selector (pierces shadow DOM)")
    ap.add_argument("--element", default="", help="capture only this element: selector, first match")
    ap.add_argument("--locale", default=None, help="browser locale, e.g. de-DE (default: system)")
    ap.add_argument("--sizes", default="", help="several sizes side by side in one PNG, e.g. phone,tablet,desktop "
                    f"({', '.join(SIZES)})")
    args = ap.parse_args()
    if args.compose:
        compose([Path(p) for p in args.compose], args.labels.split(",") if args.labels else [], Path(args.out or
                Path(args.compose[0]).with_name("composed.png")), args.dark)
        return
    if not args.url_path:
        ap.error("give a dashboard URL path, or --compose")
    cfg = wbconfig.load(required=False)
    sizes = [s.strip() for s in args.sizes.split(",") if s.strip()]
    if any(s not in SIZES for s in sizes):
        sys.exit(f"--sizes: use {', '.join(SIZES)}")
    scale = args.scale or (1 if sizes else 2 if args.mobile else 1)

    base = (os.environ.get("HA_URL") or (cfg.ha_url if cfg else None) or "http://homeassistant.local:8123").rstrip("/")
    width, height = (390, args.height) if args.mobile else (args.width, args.height)
    out_dir = Path(os.environ.get("HA_SCREENSHOT_DIR") or (cfg and cfg.screenshot_dir)
                   or Path.home() / ".cache" / "ha-workbench" / "screenshots").expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    parts = [args.url_path, args.view, args.hash, "-".join(sizes) or str(width), "dark" if args.dark else "",
             f"x{scale:g}" if args.scale else "", "click" if args.click else "",
             re.sub(r"[^a-z0-9]+", "-", args.element.lower()).strip("-")[:40]]
    out = out_dir / ("-".join(p for p in parts if p) + ".png")

    tokens = {"access_token": token(cfg), "token_type": "Bearer", "expires_in": 1800, "hassUrl": base,
              "clientId": base + "/", "expires": 10**13, "refresh_token": ""}
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except PlaywrightError:
            try:
                browser = p.chromium.launch(headless=True)
            except PlaywrightError:
                sys.exit("No browser: install Google Chrome, or run `uv run --with playwright playwright install chromium`.")
        def capture(w: int, target: Path) -> None:
            ctx_args = {"viewport": {"width": w, "height": height}, "device_scale_factor": scale,
                        "color_scheme": "dark" if args.dark else "light"}
            if args.locale:
                ctx_args["locale"] = args.locale
            ctx = browser.new_context(**ctx_args)
            ctx.add_init_script(f"localStorage.setItem('hassTokens', {json.dumps(json.dumps(tokens))});")
            page = ctx.new_page()
            page.goto(f"{base}/{args.url_path}/{args.view}".rstrip("/") + (f"#{args.hash}" if args.hash else ""),
                      wait_until="networkidle")
            if "/auth/authorize" in page.url:
                browser.close()
                sys.exit("Sign-in failed: HA shows the login page. Check the token.")
            if args.hash:
                # Without a view HA redirects to the first view and drops the hash.
                page.wait_for_timeout(1500)
                page.evaluate("h => { if (location.hash !== '#' + h) { location.hash = h; } "
                              "window.dispatchEvent(new CustomEvent('location-changed')); }", args.hash)
            page.wait_for_timeout(int(args.wait * 1000))
            if args.click:
                m = re.fullmatch(r"\s*(\d+)\s*,\s*(\d+)\s*", args.click)
                if m:
                    page.mouse.click(int(m.group(1)), int(m.group(2)))
                else:
                    page.locator(args.click).first.click()
                page.wait_for_timeout(2500)
            if args.element:
                try:
                    page.locator(args.element).first.screenshot(path=str(target), timeout=10000)
                except PlaywrightTimeout:
                    browser.close()
                    sys.exit(f"Element {args.element!r} not found or not visible.")
            else:
                page.screenshot(path=str(target))
            ctx.close()

        if not sizes:
            capture(width, out)
        else:
            # One PNG per size, then a page that shows them side by side, captured once more.
            shots = []
            for s in sizes:
                part = out.with_name(out.stem + f".{s}.png")
                capture(SIZES[s], part)
                shots.append((s, SIZES[s], part))
            sheet(browser, [(f"{s} {w}px", w, p) for s, w, p in shots], out, args.dark)
            for *_, p in shots:
                p.unlink()
        browser.close()
    print(out)


if __name__ == "__main__":
    main()
