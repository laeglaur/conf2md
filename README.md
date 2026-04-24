# conf2md

Convert a Confluence HTML space export into a clean, well-structured Markdown tree — with proper hierarchy, tables, code blocks, images, and more.

## Why?

Confluence's built-in "Export to PDF/Word" is lossy. Its HTML space export preserves everything, but the raw HTML is full of Confluence-specific markup that pandoc alone can't handle cleanly. This tool preprocesses the HTML to normalize all Confluence patterns before converting, producing Markdown that actually looks good.

## Features

- **Page hierarchy** — Rebuilds the original page tree from breadcrumbs (no flat dump)
- **Tables** — Clean pipe tables via pandoc GFM
- **Code blocks** — Syntax-highlighted fenced blocks with language detection
- **Images** — Copies all attachments and re-links them with correct relative paths
- **TOC** — Preserves Table of Contents as a navigable list
- **Expand/collapse** — Converts to `<details>/<summary>` (renders natively on GitHub)
- **Multi-column layouts** — Unwraps into linear flow
- **Info/warning/note/tip macros** — Converts to styled blockquotes with icons
- **Emoticons** — Maps Confluence emoticons to Unicode emoji
- **Color & highlight** — Preserves `<span style="color:...">` and background-color annotations
- **Attachment cleanup** — Strips the attachment list that Confluence appends to every page

## Installation

```bash
pip install conf2md
```

You also need [pandoc](https://pandoc.org/installing.html) installed and on your PATH.

## Quick start

```bash
conf2md /path/to/confluence-export
```

That's it. Output goes to `<src>_markdown/` by default.

## Usage

```bash
# Custom output directory
conf2md /path/to/confluence-export -o /path/to/output

# Strip a space/user prefix from page titles and paths
conf2md /path/to/confluence-export --space-prefix "Team Name"
```

> **Or run directly without installing:**
> ```bash
> python confluence_to_md.py /path/to/confluence-export
> ```

## Example

The [`example/`](./example) directory contains a minimal Confluence HTML export you can try immediately:

```bash
conf2md example -o example_output
```

This converts two sample pages (with a table, code block, info/warning macros, expand block, emoticons, and an image) into Markdown. Check `example_output/` for the result:

```
example_output/
├── Home.md
├── Home/
│   └── Meeting_Notes.md
└── _images/
    └── attachments/
        └── 100001/
            └── demo.png
```

### Input: Confluence HTML space export

To get the export from your own space:
1. Go to your Confluence space → **Space Settings** → **Export Space**
2. Choose **HTML** export
3. Unzip the downloaded archive — that directory is your `<src>`

The expected structure:

```
confluence-export/
├── *.html              # One HTML file per page
├── attachments/        # Images organized by page ID
│   ├── 12345678/
│   │   ├── image1.png
│   │   └── image2.jpg
│   └── ...
└── images/             # Confluence system icons (ignored)
```

### Output

```
output/
├── Page_Title.md
├── Parent_Page/
│   ├── Child_Page.md
│   └── Another_Child/
│       └── Grandchild.md
└── _images/            # All images, preserving original structure
    └── attachments/
        ├── 12345678/
        │   ├── image1.png
        │   └── image2.jpg
        └── ...
```

## What it handles

| Confluence element | Markdown output |
|---|---|
| Page hierarchy (breadcrumbs) | Nested directory tree |
| `confluenceTable` | GFM pipe tables |
| `syntaxhighlighter-pre` | Fenced code blocks with language |
| `confluence-embedded-image` | `![alt](_images/attachments/...)` |
| `toc-macro` | Preserved as list under heading |
| `expand-container` | `<details><summary>...</summary>` |
| `columnLayout` / `cell normal` | Unwrapped to linear flow |
| `confluence-information-macro` | Blockquote with icon (info/warning/note/tip) |
| Confluence emoticons | Unicode emoji |
| `<span style="color:...">` | Preserved as-is (renders in many viewers) |
| Attachment list at page end | Removed |

## License

MIT
