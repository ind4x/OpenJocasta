# OpenJocasta brand assets

The OpenJocasta mark is a Calamine Blue orb with a tilted orbit and a single bright point, the moment Jocasta is listening. It uses the same Sanzo Wada #255 palette as the HUD.

---

## Files

| File | Use |
|------|-----|
| `jocasta-mark.svg` | Master mark on a transparent background. Every other file is made from this one. |
| `jocasta-icon.svg` | App tile: the mark on a dark rounded square. Source for the desktop and PWA icons. |
| `jocasta-favicon.svg` | Simplified tile for 16 to 48 px, without the thin rings. |
| `jocasta-icon-1024.png`, `jocasta-mark-512.png` | Raster exports for places that cannot take SVG. |
| `jocasta-social.png` | 1280 x 640 link preview for GitHub and the docs site. Its source is `jocasta-social.html`. |

---

## Palette

| Name | Hex | Role |
|------|-----|------|
| Calamine Blue | `#78cdd0` | Accent, orb body |
| Ice Highlight | `#d8f4f5` | Highlights, rings |
| Pyrite Yellow | `#cab356` | Orb shading |
| Black | `#111314` | Orb edge |
| Night | `#0b0f13` | Backgrounds |
| Signal Green | `#8be8b5` | Listening status |

---

## Regenerating the app icons

Render `jocasta-icon.svg` to a 1024 x 1024 PNG (any browser or `rsvg-convert` will do), then run:

```bash
cd frontend
npx tauri icon ../assets/brand/jocasta-icon-1024.png -o /tmp/jocasta-icons
```

Copy `32x32.png`, `128x128.png`, `128x128@2x.png`, `icon.png`, `icon.icns` and `icon.ico` into `frontend/src-tauri/icons/`. The PWA icons in `frontend/public/` are the same tile resized to 192 and 512 px; `favicon.ico` is `jocasta-favicon.svg` at 16, 32 and 48 px.
