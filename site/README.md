# The landing page

One static page for https://baadev.github.io/vidette/: `index.html`, `style.css` and
`favicon.svg`. No JavaScript, no web fonts, no analytics, nothing from another origin.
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
- **Illustrations are drawn** (inline SVG and CSS), never real footage. No people's faces,
  no plates, no house numbers.
- **When the Mac app ships:** point both "Get it on GitHub" buttons at
  `https://github.com/baadev/vidette/releases/latest/download/Vidette.dmg`, rename them,
  and remove the 🚧 lines and the "Today it takes a terminal" row.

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
