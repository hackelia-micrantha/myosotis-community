#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

import html5lib
import tinycss2

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
PAGES = [WEB / "index.html", WEB / "whitepaper.html", WEB / "threat-model.html"]
TEXT_SUFFIXES = {".css", ".html", ".json", ".jsonc", ".md", ".py", ".txt", ".yaml", ".yml"}

errors: list[str] = []


def fail(message: str) -> None:
    errors.append(message)



def hex_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        raise ValueError(value)
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def luminance(value: str) -> float:
    channels = []
    for channel in hex_rgb(value):
        normalized = channel / 255
        channels.append(
            normalized / 12.92
            if normalized <= 0.04045
            else ((normalized + 0.055) / 1.055) ** 2.4
        )
    red, green, blue = channels
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ratio(foreground: str, background: str) -> float:
    first, second = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (first + 0.05) / (second + 0.05)


def css_variable(css: str, name: str) -> str | None:
    match = re.search(rf"{re.escape(name)}\s*:\s*(#[0-9a-fA-F]{{3,6}})\s*;", css)
    return match.group(1) if match else None


def parse_page(path: Path):
    text = path.read_text(encoding="utf-8")
    parser = html5lib.HTMLParser(
        tree=html5lib.getTreeBuilder("etree"),
        namespaceHTMLElements=False,
    )
    root = parser.parse(text)
    for position, code, data in parser.errors:
        fail(f"{path.relative_to(ROOT)}:{position}: HTML parse error {code}: {data}")
    return text, root


page_ids: dict[Path, set[str]] = {}
page_roots = {}

for page in PAGES:
    text, root = parse_page(page)
    page_roots[page] = root

    if root.attrib.get("lang") != "en":
        fail(f"{page.relative_to(ROOT)} must declare html lang=en")
    if root.attrib.get("data-phyllotaxis-profile") != "utility" or "data-phyllotaxis-scheme" in root.attrib:
        fail(f"{page.relative_to(ROOT)} must use Utility with system theme selection")
    if any(node.tag == "script" or any(attr.lower().startswith("on") for attr in node.attrib) for node in root.iter()):
        fail(f"{page.relative_to(ROOT)} must remain script-free")
    mains = root.findall(".//main")
    h1s = root.findall(".//h1")
    if len(mains) != 1:
        fail(f"{page.relative_to(ROOT)} must contain exactly one main landmark")
    if len(h1s) != 1:
        fail(f"{page.relative_to(ROOT)} must contain exactly one h1")

    ids = [node.attrib["id"] for node in root.iter() if "id" in node.attrib]
    duplicates = sorted({value for value in ids if ids.count(value) > 1})
    if duplicates:
        fail(f"{page.relative_to(ROOT)} contains duplicate ids: {duplicates}")
    page_ids[page] = set(ids)

    skips = [
        node
        for node in root.iter("a")
        if "skip-link" in node.attrib.get("class", "").split()
    ]
    if len(skips) != 1 or skips[0].attrib.get("href") != "#main-content":
        fail(f"{page.relative_to(ROOT)} must contain one skip link to #main-content")
    if not mains or mains[0].attrib.get("id") != "main-content":
        fail(f"{page.relative_to(ROOT)} main landmark must have id=main-content")

    navs = root.findall(".//nav")
    if not navs or any(not nav.attrib.get("aria-label") for nav in navs):
        fail(f"{page.relative_to(ROOT)} navigation landmarks must have accessible labels")

    stylesheets = [
        node.attrib.get("href", "")
        for node in root.iter("link")
        if node.attrib.get("rel") == "stylesheet"
    ]
    if stylesheets != ["assets/phyllotaxis/chroma.css", "assets/styles.css"]:
        fail(f"{page.relative_to(ROOT)} must load only the local Chroma and consumer stylesheets")

    if "fonts.googleapis.com" in text or "fonts.gstatic.com" in text:
        fail(f"{page.relative_to(ROOT)} must not depend on external font services")

for page, root in page_roots.items():
    for node in root.iter():
        for attr in ("href", "src"):
            raw = node.attrib.get(attr)
            if not raw:
                continue
            parsed = urlsplit(raw)
            if parsed.scheme or parsed.netloc or raw.startswith("mailto:"):
                continue

            target_path = parsed.path
            if target_path:
                target = (page.parent / unquote(target_path)).resolve()
                if not target.is_relative_to(WEB.resolve()):
                    fail(f"{page.relative_to(ROOT)} {attr} escapes web root: {raw}")
                    continue
                if not target.exists():
                    fail(f"{page.relative_to(ROOT)} references missing local target: {raw}")
                    continue
            else:
                target = page

            if parsed.fragment and target.suffix == ".html":
                target_ids = page_ids.get(target)
                if target_ids is None and target.exists():
                    _, target_root = parse_page(target)
                    target_ids = {
                        item.attrib["id"]
                        for item in target_root.iter()
                        if "id" in item.attrib
                    }
                    page_ids[target] = target_ids
                if parsed.fragment not in (target_ids or set()):
                    fail(
                        f"{page.relative_to(ROOT)} references missing fragment "
                        f"#{parsed.fragment} in {target.relative_to(ROOT)}"
                    )

css_path = WEB / "assets" / "styles.css"
css = css_path.read_text(encoding="utf-8")
for token in tinycss2.parse_stylesheet(css, skip_comments=True, skip_whitespace=True):
    if token.type == "error":
        fail(f"{css_path.relative_to(ROOT)} CSS parse error: {token.message}")

for required in (
    ":focus-visible",
    ".skip-link:focus",
    "@media (prefers-reduced-motion: reduce)",
):
    if required not in css:
        fail(f"{css_path.relative_to(ROOT)} missing required accessibility contract: {required}")

# Bind the shipped static assets to the independently acquired package receipt.
# Match Cloudflare's unflagged npm clean-install to the CSS-only lockfile.
npmrc = ROOT / ".npmrc"
if not npmrc.is_file() or [line.strip() for line in npmrc.read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")] != ["legacy-peer-deps=true"]:
    fail("CSS-only Phyllotaxis lockfile requires the repository-local legacy peer policy")

package_name = "@micrantha/phyllotaxis"
version = "0.1.0-alpha.3"
manifest = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
lock = json.loads((ROOT / "package-lock.json").read_text(encoding="utf-8"))
entry = lock.get("packages", {}).get("node_modules/" + package_name, {})
if manifest.get("dependencies") != {package_name: version} or entry.get("version") != version:
    fail("Phyllotaxis must be pinned to the verified release")
if entry.get("integrity") != "sha512-tEnUPBx4+eocV1cQZ2MKqFno/mPERBdVO6QEnjf7q+pF1bPcEDhlKSHwI1lB1vAJia21GTLcZuY/GuiPaOrW3w==":
    fail("Phyllotaxis package integrity differs from the verified receipt")
if entry.get("resolved") != "https://registry.npmjs.org/@micrantha/phyllotaxis/-/phyllotaxis-0.1.0-alpha.3.tgz":
    fail("Phyllotaxis package source differs from the verified receipt")
for filename, digest in (
    ("chroma.css", "1228812a080054ae901b13a7c984f92f6e801de135a8e8cec52c8fbe3849c1d5"),
    ("LICENSE.txt", "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4"),
):
    path = WEB / "assets" / "phyllotaxis" / filename
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        fail(f"{path.relative_to(ROOT)} differs from the verified npm artifact")

chroma_path = WEB / "assets" / "phyllotaxis" / "chroma.css"
chroma = chroma_path.read_text(encoding="utf-8")
for token in tinycss2.parse_stylesheet(chroma, skip_comments=True, skip_whitespace=True):
    if token.type == "error":
        fail(f"{chroma_path.relative_to(ROOT)} CSS parse error: {token.message}")

# The first palette in the pinned Chroma asset is Utility. Consumer tones
# are literal light-dark pairs; check both rather than only the light theme.
for scheme, index in (("light", 0), ("dark", 1)):
    palette = {
        role: css_variable(chroma, f"--pt-chroma-{scheme}-{role}")
        for role in ("canvas", "surface", "text", "text-muted", "link", "link-visited")
    }
    backgrounds = [palette["canvas"], palette["surface"]]
    for name in ("surface-blue", "surface-green", "surface-amber", "surface-lilac",
                 "section-heading", "interactive-hover"):
        match = re.search(
            rf"--myosotis-{name}:\s*light-dark\((#[0-9a-fA-F]{{6}}),\s*(#[0-9a-fA-F]{{6}})\)",
            css,
        )
        if match is None:
            fail(f"missing consumer palette {name}")
        else:
            backgrounds.append(match.group(index + 1))
    for role in ("text", "text-muted", "link", "link-visited"):
        for background in backgrounds:
            foreground = palette[role]
            if not foreground or not background:
                fail(f"{scheme}: missing contrast token {role}")
            elif contrast_ratio(foreground, background) < 4.5:
                fail(f"{scheme}: contrast {role} {foreground} on {background} is below AA")
    note = []
    for role in ("text", "background"):
        match = re.search(
            rf"--myosotis-note-{role}:\s*light-dark\((#[0-9a-fA-F]{{6}}),\s*(#[0-9a-fA-F]{{6}})\)",
            css,
        )
        if match:
            note.append(match.group(index + 1))
    if len(note) != 2 or contrast_ratio(*note) < 4.5:
        fail(f"{scheme}: note contrast is below AA or palette missing")

wrangler_text = (ROOT / "wrangler.jsonc").read_text(encoding="utf-8")
try:
    wrangler = json.loads(wrangler_text)
except json.JSONDecodeError as error:
    fail(f"wrangler.jsonc must remain parseable by the current JSON-only config: {error}")
else:
    if wrangler.get("name") != "myosotis-community":
        fail("wrangler.jsonc must retain the myosotis-community worker name")
    if wrangler.get("assets", {}).get("directory") != "./web":
        fail("wrangler.jsonc must serve ./web as the static asset directory")

workflow_path = ROOT / ".github" / "workflows" / "site-validation.yml"
workflow = workflow_path.read_text(encoding="utf-8")
if not re.search(r"(?m)^permissions:\s*\n\s+contents:\s+read\s*$", workflow):
    fail("site-validation workflow must default to contents: read")
for line in workflow.splitlines():
    stripped = line.strip()
    if not stripped.startswith("uses:"):
        continue
    action = stripped.split(":", 1)[1].strip()
    if not re.search(r"@[0-9a-f]{40}(?:\s+#.*)?$", action):
        fail(f"third-party action is not pinned to an immutable SHA: {action}")

headers_path = WEB / "_headers"
headers = headers_path.read_text(encoding="utf-8")
required_headers = {
    "Content-Security-Policy:": ("default-src 'none'", "frame-ancestors 'none'"),
    "Referrer-Policy:": ("no-referrer",),
    "X-Content-Type-Options:": ("nosniff",),
    "Permissions-Policy:": ("camera=()", "microphone=()", "geolocation=()"),
    "Strict-Transport-Security:": ("max-age=",),
}
for name, required_values in required_headers.items():
    line = next((line.strip() for line in headers.splitlines() if line.strip().startswith(name)), None)
    if line is None:
        fail(f"web/_headers missing {name}")
        continue
    for value in required_values:
        if value not in line:
            fail(f"web/_headers {name} missing required value {value!r}")

security_text = (WEB / ".well-known" / "security.txt").read_text(encoding="utf-8")
expires = next((line.split(":", 1)[1].strip() for line in security_text.splitlines() if line.startswith("Expires:")), None)
if expires is None:
    fail("web/.well-known/security.txt is missing Expires")
else:
    expiry = datetime.fromisoformat(expires.replace("Z", "+00:00"))
    if expiry <= datetime.now(timezone.utc):
        fail("web/.well-known/security.txt is expired")



bad_names = ("Myo" + "tosis", "Mys" + "otosis")
private_repo = re.compile(r"github\.com/hackelia-micrantha/myosotis(?:[/?#\"'<>]|$)")
for path in ROOT.rglob("*"):
    if not path.is_file() or path.suffix not in TEXT_SUFFIXES:
        continue
    if any(part in {".git", "result", "node_modules"} for part in path.parts):
        continue
    text = path.read_text(encoding="utf-8", errors="replace")
    for bad in bad_names:
        if bad in text:
            fail(f"{path.relative_to(ROOT)} contains obsolete project spelling {bad}")
    if path.is_relative_to(WEB) and private_repo.search(text):
        fail(f"{path.relative_to(ROOT)} exposes the private canonical repository path")

if errors:
    print("site validation failed:", file=sys.stderr)
    for error in errors:
        print(f"- {error}", file=sys.stderr)
    raise SystemExit(1)

print("site validation passed")
