"""Maintain/check static HTML CSP hashes and pinned CDN integrity.

No frontend build step. Run --write after intentionally editing inline JS,
then review the resulting vercel.json diff. --verify-cdn downloads ONLY the
two explicitly pinned public assets and checks their bytes against SRI.
Never sends project credentials or reads .env.
"""
import argparse
import base64
import hashlib
import json
import re
from pathlib import Path
from html.parser import HTMLParser
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "Dashboard/index.html"
CONFIG = ROOT / "vercel.json"
CHART_URL = "https://cdn.jsdelivr.net/npm/chart.js@4.5.1/dist/chart.umd.min.js"
FONT_URL = "https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/css/all.min.css"
ASSETS = {
    CHART_URL: "sha384-jb8JQMbMoBUzgWatfe6COACi2ljcDdZQ2OxczGA3bGNeWe+6DChMTBJemed7ZnvJ",
    FONT_URL: "sha512-iecdLmaskl7CVkqkXNQ/ZH/XLlvWZOJyj7Yy7tcenmpD1ypASozpmT/E0iPtmFIB46ZmdtAc9eNBvH0H/ZpiBw==",
}


class PageAudit(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.assets = {}
        self.in_script = False
        self.inline = []
        self.buffer = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        assert not any(k.startswith("on") for k in attrs), "Inline event attribute"
        if tag == "script":
            if "src" in attrs:
                self.check_asset(attrs, "src")
            else:
                assert not attrs, "Unexpected inline script attributes"
                self.in_script, self.buffer = True, []
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.check_asset(attrs, "href")

    def handle_data(self, data):
        if self.in_script:
            self.buffer.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.in_script:
            self.inline.append("".join(self.buffer))
            self.in_script = False

    def check_asset(self, attrs, key):
        url = attrs[key]
        assert url in ASSETS and url not in self.assets, "Unapproved or duplicate CDN asset"
        assert attrs.get("integrity") == ASSETS[url], "Unexpected SRI"
        assert attrs.get("crossorigin") == "anonymous", "Missing anonymous CORS"
        self.assets[url] = attrs["integrity"]


def hash_source(text):
    return "sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii")


def make_policy():
    text = HTML.read_text(encoding="utf-8")
    audit = PageAudit()
    audit.feed(text)
    assert audit.assets == ASSETS and len(audit.inline) == 2
    # Also inspect templates inside JS, which HTMLParser treats as script data.
    assert not re.search(r"\bon[a-z]+\s*=\s*['\"]", text), "Residual inline handler template"
    assert "cdn.quilljs.com" not in text and "new Quill(" not in text
    sources = " ".join("'" + item + "'" for item in [*(hash_source(s) for s in audit.inline), ASSETS[CHART_URL]])
    return "; ".join([
        "default-src 'none'", "script-src " + sources, "script-src-attr 'none'",
        "style-src 'self' 'unsafe-inline' " + FONT_URL,
        "font-src 'self' https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/webfonts/",
        "img-src 'self' https: data: blob:", "connect-src 'self'",
        "object-src 'none'", "base-uri 'none'", "frame-ancestors 'none'",
        "frame-src 'none'", "form-action 'none'", "worker-src 'none'",
        "media-src 'none'", "manifest-src 'none'", "upgrade-insecure-requests"
    ])


def verify_cdn():
    for url, sri in ASSETS.items():
        algorithm, expected = sri.split("-", 1)
        with urllib.request.urlopen(url, timeout=20) as response:
            assert response.geturl() == url, "Unexpected CDN redirect"
            body = response.read(3 * 1024 * 1024)
        actual = base64.b64encode(hashlib.new(algorithm, body).digest()).decode("ascii")
        assert actual == expected, "CDN bytes do not match pinned SRI"
        print("SRI verified:", url)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--verify-cdn", action="store_true")
    args = parser.parse_args()
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    headers = [header for route in config["headers"] if route["source"] == "/(.*)"
               for header in route["headers"] if header["key"] == "Content-Security-Policy"]
    assert len(headers) == 1, "Expected one enforce-mode CSP header"
    expected = make_policy()
    if args.write:
        headers[0]["value"] = expected
        CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        assert headers[0]["value"] == expected, "Stale CSP hash: review and run scripts/dashboard_csp.py --write"
    print("Static Dashboard CSP hashes and asset allowlist: PASS")
    if args.verify_cdn:
        verify_cdn()
