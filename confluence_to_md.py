#!/usr/bin/env python3
"""
confluence-to-markdown

Convert a Confluence HTML space export into a clean, readable Markdown tree.

Features
--------
- Rebuilds the original page hierarchy from breadcrumbs
- Converts tables, code blocks, TOC, expand/collapse blocks, info macros
- Copies and re-links all images so they render locally
- Preserves text color / highlight annotations
- Converts Confluence emoticons to Unicode emoji

Requirements: Python 3.8+, pandoc (https://pandoc.org)
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from html.parser import HTMLParser

IMG_DIR = "_images"  # shared image directory name inside output


# ---------------------------------------------------------------------------
# Metadata extraction
# ---------------------------------------------------------------------------

class _MetaParser(HTMLParser):
    """Extract page title and breadcrumb path from Confluence HTML."""

    def __init__(self):
        super().__init__()
        self._in_breadcrumb = False
        self._in_link = False
        self._in_title = False
        self.crumbs: list[str] = []
        self.title: str = ""

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if d.get("id") == "breadcrumbs":
            self._in_breadcrumb = True
        if d.get("id") == "title-text":
            self._in_title = True
        if self._in_breadcrumb and tag == "a":
            self._in_link = True

    def handle_endtag(self, tag):
        if tag == "ol" and self._in_breadcrumb:
            self._in_breadcrumb = False
        if tag == "a":
            self._in_link = False
        if tag == "span" and self._in_title:
            self._in_title = False

    def handle_data(self, data):
        if self._in_link:
            self.crumbs.append(data.strip())
        if self._in_title and data.strip():
            self.title = data.strip()


def _get_meta(html_path: str, space_prefix: str | None = None):
    """Return (title, crumbs) for a Confluence HTML page."""
    with open(html_path, "r", encoding="utf-8") as f:
        html = f.read()
    p = _MetaParser()
    p.feed(html)
    title = p.title
    crumbs = list(p.crumbs)

    # Strip the space prefix from title and breadcrumbs (e.g. "Team : Page Title")
    if space_prefix:
        title = title.replace(f"{space_prefix} : ", "").strip()
        crumbs = [c for c in crumbs if c != space_prefix and not c.endswith("'s Home")
                  and c != f"{space_prefix}'s Home"]

    return title, crumbs


# ---------------------------------------------------------------------------
# HTML pre-processing (before pandoc)
# ---------------------------------------------------------------------------

_EMOTICON_MAP = {
    "(tick)": "\u2705", "(error)": "\u274c", "(warning)": "\u26a0\ufe0f",
    "(info)": "\u2139\ufe0f", "(question)": "\u2753", "(on)": "\U0001f4a1",
    "(off)": "\U0001f4a4", "(star)": "\u2b50", "(thumbs-up)": "\U0001f44d",
    "(thumbs-down)": "\U0001f44e", "(plus)": "\u2795", "(minus)": "\u2796",
    "(cross)": "\u274c",
}


def _preprocess_html(html_path: str) -> str:
    """Transform Confluence-specific HTML into cleaner HTML that pandoc handles well."""
    with open(html_path, "r", encoding="utf-8") as f:
        html = f.read()

    # --- Extract main-content div, stop before attachments / footer ---
    start = re.search(r'<div[^>]*id="main-content"[^>]*>', html)
    if start:
        content = html[start.end():]
        attach = re.search(r'<div[^>]*class="pageSection[^"]*"', content)
        footer = re.search(r'<div\s+id="footer"', content)
        end_pos = len(content)
        if attach:
            end_pos = min(end_pos, attach.start())
        if footer:
            end_pos = min(end_pos, footer.start())
        content = content[:end_pos]
        content = re.sub(r'(\s*</div>\s*)+$', '', content)
    else:
        content = html

    # --- Metadata & style blocks ---
    content = re.sub(r'<div class="page-metadata">.*?</div>', '', content, flags=re.DOTALL)
    content = re.sub(r'<style[^>]*>.*?</style>', '', content, flags=re.DOTALL)

    # --- TOC macro → keep as list, add heading ---
    def _convert_toc(m):
        toc_html = m.group(0)
        toc_html = re.sub(r"<div class='toc-macro[^']*'>", '<div class="toc">', toc_html)
        toc_html = re.sub(r'<div class="toc-macro[^"]*">', '<div class="toc">', toc_html)
        return '<h6>Table of Contents</h6>' + toc_html

    content = re.sub(r"<div class='toc-macro[^']*'>.*?</div>\s*</p>",
                     _convert_toc, content, flags=re.DOTALL)
    content = re.sub(r'<div class="toc-macro[^"]*">.*?</div>\s*</p>',
                     _convert_toc, content, flags=re.DOTALL)

    # --- Expand / collapse blocks → <details>/<summary> ---
    def _convert_expand(m):
        block = m.group(0)
        title_m = re.search(r'expand-control-text[^>]*>([^<]+)<', block)
        title = title_m.group(1).strip() if title_m else "Details"
        content_m = re.search(r'<div[^>]*class="expand-content"[^>]*>(.*)', block, re.DOTALL)
        inner = re.sub(r'</div>\s*</div>\s*$', '', content_m.group(1)) if content_m else ""
        return f'<details><summary><strong>{title}</strong></summary>\n{inner}\n</details>'

    content = re.sub(
        r'<div[^>]*class="expand-container"[^>]*>.*?</div>\s*</div>\s*</div>',
        _convert_expand, content, flags=re.DOTALL)
    content = re.sub(
        r'<div[^>]*class="expand-container"[^>]*>.*?(?=<div[^>]*class="expand-container"|</div>\s*</div>\s*</div>)',
        _convert_expand, content, flags=re.DOTALL)

    # --- Column layouts → unwrap ---
    for cls in ("columnLayout", "cell normal", "innerCell"):
        content = re.sub(rf'<div[^>]*class="[^"]*{cls}[^"]*"[^>]*>', '', content)

    # --- Info / warning / note / tip macros → blockquote ---
    def _convert_macro(m):
        block = m.group(0)
        for key in ("warning", "note", "tip"):
            if f"confluence-information-macro-{key}" in block:
                macro_type = key
                break
        else:
            macro_type = "info"
        body_m = re.search(r'<div class="confluence-information-macro-body"[^>]*>(.*?)</div>',
                           block, re.DOTALL)
        body = body_m.group(1) if body_m else ""
        icon = {"info": "\u2139\ufe0f", "warning": "\u26a0\ufe0f",
                "note": "\U0001f4dd", "tip": "\U0001f4a1"}[macro_type]
        return f'<blockquote><p><strong>{icon} {macro_type.upper()}</strong></p>{body}</blockquote>'

    content = re.sub(
        r'<div[^>]*class="[^"]*confluence-information-macro[^"]*"[^>]*>.*?</div>\s*</div>',
        _convert_macro, content, flags=re.DOTALL)

    # --- Emoticons → emoji ---
    for alt, emoji in _EMOTICON_MAP.items():
        content = re.sub(
            rf'<img[^>]*class="emoticon[^"]*"[^>]*alt="{re.escape(alt)}"[^>]*/?>',
            emoji, content)
    content = re.sub(r'<img[^>]*class="emoticon[^"]*"[^>]*/?>',  '', content)

    # --- Simplify code blocks ---
    def _simplify_code(m):
        block = m.group(0)
        lang = ""
        lang_m = re.search(r'brush:\s*(\w+)', block)
        if lang_m:
            lang = {"bash": "bash", "python": "python", "java": "java",
                     "js": "javascript", "xml": "xml", "sql": "sql",
                     "cpp": "cpp", "c": "c", "plain": "", "text": ""
                     }.get(lang_m.group(1).lower(), lang_m.group(1).lower())
        pre_m = re.search(r'<pre[^>]*>(.*?)</pre>', block, re.DOTALL)
        if pre_m:
            code = pre_m.group(1)
            cls = f' class="language-{lang}"' if lang else ''
            return f'<pre><code{cls}>{code}</code></pre>'
        return block

    content = re.sub(
        r'<div[^>]*class="[^"]*code panel[^"]*"[^>]*>.*?</pre>.*?</div>\s*</div>',
        _simplify_code, content, flags=re.DOTALL)

    # --- Fix image paths ---
    def _fix_img(m):
        tag = m.group(0)
        src_m = re.search(r'src="([^"]+)"', tag)
        if not src_m:
            return tag
        src = src_m.group(1)
        if 'images/icons/' in src or 'bullet_blue' in src:
            return ''
        new_src = f'{IMG_DIR}/{src}'
        alt_m = re.search(r'alt="([^"]*)"', tag)
        alt = alt_m.group(1) if alt_m else ''
        return f'<img src="{new_src}" alt="{alt}">'

    content = re.sub(r'<img[^>]*class="confluence-embedded-image[^>]*/?>',
                     _fix_img, content)
    content = re.sub(
        r'<span[^>]*class="[^"]*confluence-embedded-file-wrapper[^"]*"[^>]*>(.*?)</span>',
        r'\1', content, flags=re.DOTALL)

    # --- Tables ---
    content = re.sub(r'<div class="table-wrap">', '', content)
    content = re.sub(r'<table[^>]*class="[^"]*confluenceTable[^"]*"[^>]*>', '<table>', content)
    content = re.sub(r'<table[^>]*class="wrapped[^"]*"[^>]*>', '<table>', content)
    content = re.sub(r'class="confluenceTh"', '', content)
    content = re.sub(r'class="confluenceTd"', '', content)
    content = re.sub(r'<colgroup>.*?</colgroup>', '', content, flags=re.DOTALL)
    content = re.sub(r'\s*scope="col"', '', content)

    # --- Misc wrapper cleanup ---
    content = re.sub(r'<div class="content-wrapper">', '', content)
    content = re.sub(r'\s*class="auto-cursor-target"', '', content)
    content = re.sub(r'\s*class="[^"]*relative-table[^"]*"', '', content)
    content = re.sub(r'\s*style="width:[^"]*"', '', content)
    content = re.sub(r'<span[^>]*class="ui-provider[^"]*"[^>]*>(.*?)</span>',
                     r'\1', content, flags=re.DOTALL)
    content = re.sub(r'<div[^>]*class="[^"]*contentLayout[^"]*"[^>]*>', '', content)
    content = re.sub(r'\s*class="external-link"', '', content)
    content = re.sub(r'\s*rel="nofollow"', '', content)

    # --- Color / highlight preservation ---
    def _simplify_color(m):
        style, inner = m.group(1), m.group(2)
        color_m = re.search(r'color:\s*rgb\([^)]*\)', style)
        bg_m = re.search(r'background-color:\s*[^;"]+', style)
        parts = [x.group() for x in (color_m, bg_m) if x]
        if parts:
            return f'<span style="{"; ".join(parts)}">{inner}</span>'
        return inner

    content = re.sub(
        r'<span[^>]*style="([^"]*(?:color|background-color)[^"]*)"[^>]*>(.*?)</span>',
        _simplify_color, content, flags=re.DOTALL)

    # --- Remove non-semantic style / data attributes ---
    content = re.sub(r'\s*style="vertical-align:\s*top"', '', content)
    content = re.sub(r'\s*style="letter-spacing:\s*[^"]*"', '', content)
    content = re.sub(r'<img[^>]*bullet_blue[^>]*/?>',  '', content)
    content = re.sub(r'\s*data-\w+="[^"]*"', '', content)

    return content


# ---------------------------------------------------------------------------
# pandoc conversion + Markdown post-processing
# ---------------------------------------------------------------------------

def _convert_html_to_md(html_path: str, rel_depth: int) -> str:
    """Run pandoc then clean up the Markdown output."""
    content_html = _preprocess_html(html_path)

    with tempfile.NamedTemporaryFile(mode='w', suffix='.html', delete=False,
                                     encoding='utf-8') as tmp:
        tmp.write(content_html)
        tmp_path = tmp.name
    try:
        result = subprocess.run(
            ["pandoc", tmp_path, "-f", "html", "-t", "gfm+pipe_tables", "--wrap=none"],
            capture_output=True, text=True)
        md = result.stdout
    finally:
        os.unlink(tmp_path)

    # Fix image paths for the file's directory depth
    prefix = "../" * rel_depth
    md = re.sub(rf'!\[([^\]]*)\]\({re.escape(IMG_DIR)}/',
                rf'![\1]({prefix}{IMG_DIR}/', md)
    md = re.sub(rf'src="{re.escape(IMG_DIR)}/',
                f'src="{prefix}{IMG_DIR}/', md)

    # Strip anchors
    md = re.sub(r'\s*\{#[^}]+\}', '', md)

    # Strip non-style <span> wrappers (keep <span style="color:...">)
    for _ in range(3):
        md = re.sub(r'<span(?:\s+(?!style)[^>]*)?\s*>(.*?)</span>', r'\1',
                    md, flags=re.DOTALL)

    # Remaining <img> → markdown syntax
    def _img_to_md(m):
        tag = m.group(0)
        if 'placeholder/error' in tag or 'transform-error' in tag:
            return ''
        src_m = re.search(r'src="([^"]*)"', tag)
        if not src_m:
            return ''
        alt_m = re.search(r'alt="([^"]*)"', tag)
        return f'![{alt_m.group(1) if alt_m else ""}]({src_m.group(1)})'

    md = re.sub(r'<img\s[^>]*/?\s*>', _img_to_md, md)

    # Leftover structural HTML
    md = re.sub(r'<colgroup>.*?</colgroup>', '', md, flags=re.DOTALL)
    md = re.sub(r'<div[^>]*class="toc[^"]*"[^>]*>\s*', '', md)
    md = re.sub(r'<div[^>]*class="contentLayout[^"]*"[^>]*>\s*', '', md)
    md = re.sub(r'<div[^>]*>\s*</div>', '', md, flags=re.DOTALL)
    md = re.sub(r'^\s*</div>\s*$', '', md, flags=re.MULTILINE)
    md = re.sub(r'<a\s+href="([^"]*)"[^>]*>(.*?)</a>', r'[\2](\1)', md, flags=re.DOTALL)
    md = re.sub(r'<!--.*?-->', '', md, flags=re.DOTALL)
    md = re.sub(r'<br\s*/?>', '  \n', md)

    # Whitespace
    md = re.sub(r'^\\\s*$', '', md, flags=re.MULTILINE)
    md = re.sub(r'\n{3,}', '\n\n', md)

    return md.strip()


# ---------------------------------------------------------------------------
# Filesystem helpers
# ---------------------------------------------------------------------------

def _safe_filename(name: str, max_len: int = 80) -> str:
    name = name.replace('\u2018', "'").replace('\u2019', "'")
    name = name.replace('\u201c', '"').replace('\u201d', '"')
    name = re.sub(r"[/\\:*?\"<>|']", '_', name)
    name = re.sub(r'\s+', '_', name)
    return name[:max_len] if len(name) > max_len else name


def _copy_images(src_dir: str, dst_dir: str):
    """Copy attachments/ tree and root-level images into *dst_dir*/_images/."""
    img_dst = os.path.join(dst_dir, IMG_DIR)
    os.makedirs(img_dst, exist_ok=True)

    att_src = os.path.join(src_dir, "attachments")
    att_dst = os.path.join(img_dst, "attachments")
    if os.path.isdir(att_src):
        if os.path.exists(att_dst):
            shutil.rmtree(att_dst)
        shutil.copytree(att_src, att_dst)
        print(f"  Copied attachments/ ({sum(len(f) for _, _, f in os.walk(att_dst))} files)")

    count = 0
    for f in os.listdir(src_dir):
        if f.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.svg')):
            s, d = os.path.join(src_dir, f), os.path.join(img_dst, f)
            if not os.path.exists(d):
                shutil.copy2(s, d)
                count += 1
    if count:
        print(f"  Copied {count} root-level images")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def convert(src_dir: str, dst_dir: str, *, space_prefix: str | None = None):
    """Convert all HTML files in *src_dir* to Markdown in *dst_dir*."""

    # Verify pandoc is available
    if shutil.which("pandoc") is None:
        print("ERROR: pandoc not found. Install it from https://pandoc.org", file=sys.stderr)
        sys.exit(1)

    os.makedirs(dst_dir, exist_ok=True)

    print("Copying images...")
    _copy_images(src_dir, dst_dir)

    html_files = sorted(f for f in os.listdir(src_dir)
                        if f.endswith(".html") and f != "index.html")
    print(f"Converting {len(html_files)} HTML pages...")

    converted = skipped = errors = 0

    for fname in html_files:
        fpath = os.path.join(src_dir, fname)
        try:
            title, crumbs = _get_meta(fpath, space_prefix)
            if not title:
                skipped += 1
                continue

            # Build output directory from breadcrumbs
            dir_path = dst_dir
            for crumb in crumbs:
                dir_path = os.path.join(dir_path, _safe_filename(crumb))
            os.makedirs(dir_path, exist_ok=True)

            rel_depth = len(os.path.relpath(dir_path, dst_dir).split(os.sep))
            if os.path.relpath(dir_path, dst_dir) == '.':
                rel_depth = 0

            md_content = _convert_html_to_md(fpath, rel_depth)
            if not md_content or len(md_content) < 10:
                skipped += 1
                continue

            md_content = f"# {title}\n\n{md_content}"

            out_path = os.path.join(dir_path, _safe_filename(title) + ".md")
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(md_content)

            converted += 1
        except Exception as e:
            print(f"  ERROR {fname}: {e}", file=sys.stderr)
            errors += 1

    print(f"\nDone: {converted} converted, {skipped} skipped, {errors} errors")
    print(f"Output: {dst_dir}")


def main():
    parser = argparse.ArgumentParser(
        prog="confluence-to-markdown",
        description="Convert a Confluence HTML space export to clean Markdown.",
    )
    parser.add_argument("src", help="Path to the unzipped Confluence HTML export directory")
    parser.add_argument("-o", "--output", default=None,
                        help="Output directory (default: <src>_markdown)")
    parser.add_argument("--space-prefix", default=None,
                        help="Confluence space/user prefix to strip from titles and breadcrumbs "
                             "(e.g. 'Yan, Kolorin')")
    args = parser.parse_args()

    src = os.path.abspath(args.src)
    dst = os.path.abspath(args.output) if args.output else src.rstrip('/') + "_markdown"

    if not os.path.isdir(src):
        print(f"ERROR: {src} is not a directory", file=sys.stderr)
        sys.exit(1)

    convert(src, dst, space_prefix=args.space_prefix)


if __name__ == "__main__":
    main()
