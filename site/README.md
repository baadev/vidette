# The landing page

One static page for https://baadev.github.io/vidette/: `index.html`, `style.css`,
`favicon.svg` and the camera frames in `img/`. No JavaScript, no web fonts, no analytics,
nothing from another origin.
The page's Content-Security-Policy (a `<meta>` in `index.html`) blocks anything else, so
"loads nothing from anyone else" stays true even after a careless edit.

## Updating it

```bash
python3 -m http.server 8000 -d site    # then open http://127.0.0.1:8000
```

- **Paths stay relative** (`style.css`, not `/style.css`): the page lives under `/vidette/`
  on github.io and at the root of a custom domain.
- **The project's honesty rules apply here too.** No accuracy claim without its dataset
  and size (as in [docs/eval.md](../docs/eval.md)); unfinished things carry the status
  legend's 🚧; nothing designed is shown as working.
- **Pictures are generated camera frames**, never real footage, and the page says so under
  each one and in its alt text ([below](#the-pictures)). No faces, no plates, no logos, no
  text except the camera's own overlay (its name and clock). Check every new frame by eye.
- **Above the first screen** only the porch frame loads (`fetchpriority="high"`, about
  115 KB as AVIF at 2x); everything below it has `loading="lazy"`.
- **When the Mac app ships:** point both "Get it on GitHub" buttons at
  `https://github.com/baadev/vidette/releases/latest/download/Vidette.dmg`, rename them,
  and remove the 🚧 lines and the "Today it takes a terminal" row.

## The pictures

One imaginary installation, three cameras, one night: **FRONT DOOR** over a porch,
**DRIVEWAY** looking back at the house, **OFFICE** indoors. Every frame was made with
Nano Banana Pro (`gemini-3-pro-image-preview`, 16:9) on 2 December 2026, then turned grey
and resized with sharp into `img/<name>-<width>.avif` and `.jpg` (JPEG is the fallback).
The full-size originals are not in the repository.

| File | How it was made |
|---|---|
| `porch-person` | Text to image, Nano Banana Pro (`gemini-3-pro-image-preview`), 16:9, exploratory batch of 02.12.2026. Prompt: "Photorealistic still frame from a home security camera at night, infrared night vision, monochrome cool grey, camera mounted above a front porch, wide-angle lens with slight fisheye distortion, real CCTV sensor noise. A person in a dark hooded jacket stands at the front door with one hand on the handle, seen from behind and slightly to the side, face not visible. The porch light is off. A tiny on-screen overlay reads 'FRONT DOOR' at top left and '02:14:07' at top right in a small white monospace font. No other text. Tense, quiet, realistic." It is the reference image for every frame below. |
| `porch-moth`, `porch-cat`, `porch-headlights`, `porch-spider`, `porch-rain` | Image edit with `porch-person` as the reference and the prompt *Common* plus the change below. |
| `driveway-camera`, `office-shelf` | Image edit with `porch-person` as the reference for the look; prompts below. |

**Common** (the clock differs per frame): *The attached image is a night frame from a home
security camera called FRONT DOOR: infrared, black and white, fisheye wide angle, sensor
noise, the overlay text "FRONT DOOR" in the top-left corner and a clock in the top-right
corner. Produce another frame from exactly the same camera: same position, same framing
and lens distortion, same porch, door, railing, siding, lamp and lighting. The person with
the backpack is gone: nobody is on the porch. Keep the overlay "FRONT DOOR" top-left in the
same font, and set the clock top-right to HH:MM:SS. No other text anywhere, no faces, no
license plates. Change only this:*

- `porch-moth` (23:41:52): *a large moth flutters a few centimetres in front of the lens,
  photographed for real: soft, fuzzy and translucent, motion-blurred wings with visible
  scales and veins, antennae, glowing in the infrared illuminator but not a flat white
  cut-out; it covers the upper left third of the frame and the porch is still visible
  through and around it.*
- `porch-cat` (00:26:13): *a cat sits on the porch floor in front of the door, looking
  towards the camera, its eyes glowing bright in the infrared.*
- `porch-headlights` (01:12:40): *a passing car's headlights shine in from the dark street
  far beyond the railing on the left: two blinding glare spots with lens flare and long
  horizontal light streaks across the left part of the frame, washing out the railing.
  Only light and glare; the car body is not visible at all, and there is no rectangle or
  plate between or under the lights.*
- `porch-spider` (03:05:31): *a spider hangs on its thread directly in front of the lens,
  out of focus and glowing white in the infrared, with silky web strands stretched across
  the lens that catch the light.*
- `porch-rain` (04:47:09): *heavy rain at night: raindrops lit by the infrared illuminator
  fall as bright streaks, a few big out-of-focus water drops sit on the lens, the porch
  floor is wet and shiny.*
- `driveway-camera`: *The attached image is a frame from the FRONT DOOR camera of a house:
  infrared night vision, black and white, fisheye wide angle, sensor noise, overlay text in
  a plain white font on black boxes. Make a frame from a second camera of the same
  installation, called DRIVEWAY, at nearly the same moment: the overlay "DRIVEWAY" top-left
  in the same font and the clock "02:14:05" top-right, the same infrared look, wide angle
  and sensor noise. This camera is mounted on the garage corner and looks back along the
  front of the same house (the same pale horizontal siding and white trim) towards the
  porch and the driveway. Prominent in the upper right foreground: a small white bullet
  security camera with a short sun shield, mounted on a bracket under the eave of the roof,
  its infrared LEDs glowing faintly, with no logo or text on it. Below: an empty concrete
  driveway, a strip of lawn, the porch railing further away. No people, no cars, no faces,
  no license plates, no text except the overlay.*
- `office-shelf`: *The attached image shows the look of this home's security cameras:
  infrared night vision, black and white, fisheye wide angle, sensor noise, overlay text in
  a plain white font on black boxes. Make a frame from an indoor camera of the same
  installation, called OFFICE, mounted high in a corner of a small home office at night: the
  overlay "OFFICE" top-left in the same font and the clock "02:14:07" top-right. In the
  frame: a wall shelf above a desk; on the shelf a small square desktop computer, a low box
  with rounded corners whose top is completely plain and blank: no apple, no logo, no
  emblem, no brand, no lettering anywhere on it; a tiny status light glows on its front.
  Next to it a Wi-Fi router with antennas and small lights (also without any logo or
  lettering), a few cables; below, a desk with a closed notebook and a mug, an office
  chair. The room is dark, lit only by the camera's infrared. No screens showing anything,
  no people, no faces, no logos anywhere, no text except the overlay.*

Rejected on the way: a moth drawn as a flat white cut-out, headlights with a blank
plate-shaped rectangle between them, and an office frame whose computer carried a
vendor's logo. Each was generated again with the wording above.

[`docs/assets/hero.webp`](../docs/assets/hero.webp), at the top of the repository's
README, is a screenshot of this page's first screen (the porch frame and the alert
mock-up) taken with Playwright at 1440 px, 2x.

## Publishing

### With GitHub Actions (the workflow is in the repo)

[`.github/workflows/pages.yml`](../.github/workflows/pages.yml) publishes `site/` (without
this README) on every push to `v0.2` that touches it, or by hand from the Actions tab.
Once, before the first run:

1. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
2. **Settings → Environments → github-pages → Deployment branches and tags:** add `v0.2`.
   By default only the default branch (`main`) may deploy, and the run would be refused.
3. Merge the page into `v0.2`, or run **Actions → Pages → Run workflow** on `v0.2`.

### From a branch, without Actions

Pages can serve a branch only from `/` or `/docs`, so `site/` goes to a branch of its own:

```bash
git subtree split --prefix site -b gh-pages
git push -f origin gh-pages
```

Then **Settings → Pages → Source: Deploy from a branch → `gh-pages`, `/ (root)`**. The
`.nojekyll` file keeps Jekyll out. Repeat both commands after every change.

### A custom domain (for example `vidette.baadev.com`, DNS at Cloudflare)

1. **Verify the domain first**, so nobody else can claim the subdomain: your GitHub
   **Settings → Pages → Add a domain → `baadev.com`**, then add the TXT record GitHub shows
   (`_github-pages-challenge-baadev`) in Cloudflare.
2. **Cloudflare → DNS:** `CNAME vidette → baadev.github.io`, proxy status **DNS only**
   (grey cloud). Behind Cloudflare's proxy GitHub cannot issue the certificate.
3. **Repository Settings → Pages → Custom domain:** `vidette.baadev.com`, save, wait for
   the DNS check and the certificate, then tick **Enforce HTTPS**.

With the Actions workflow no `CNAME` file is needed (GitHub ignores it there); with the
branch method, GitHub commits one to `gh-pages` when you save the domain. If the
`baadev.github.io` user site ever gets a custom domain of its own, project pages such as
this one redirect under it.
