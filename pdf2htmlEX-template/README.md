# pdf2htmlEX Template

This directory contains a customized pdf2htmlEX `manifest` and supporting assets
used by the Paper Library backend when converting PDFs to HTML.

## Files

- `manifest` — HTML template that embeds:
  - Default pdf2htmlEX styles and viewer scripts
  - Collapsed-by-default sidebar CSS
  - An explicit `☰ Outline` toggle button
  - The Paper Library download-button module
- `base.min.css`, `fancy.min.css` — pdf2htmlEX default styles
- `pdf2htmlEX.min.js`, `compatibility.min.js` — pdf2htmlEX viewer scripts
- `pdf2htmlEX-64x64.png` — loading indicator image

## Usage

The backend passes `--data-dir <project-root>/pdf2htmlEX-template` to
`pdf2htmlEX`. This replaces post-processing injection of the download button and
sidebar toggle.

## Customization

Edit `manifest` to change the generated HTML structure. Refer to the
[pdf2htmlEX manifest syntax](https://github.com/pdf2htmlEX/pdf2htmlEX/wiki)
for details.
