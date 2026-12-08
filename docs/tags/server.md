# Tag: `server`

[← index](../REPO_TAGS.md) · 9 files

| File | Links | Queries |
| --- | --- | --- |
| `triad/pwa/__init__.py` | `triad/server.py`<br>`triad/pwa/index.html`<br>`triad/pwa/manifest.json` | `how are PWA shell assets served safely without path traversal` |
| `triad/pwa/app.css` | `triad/pwa/index.html`<br>`triad/server.py` | `how is the Triad PWA control plane styled across desktop and mobile` |
| `triad/pwa/app.js` | `triad/pwa/index.html`<br>`triad/server.py` | `how does the Triad PWA talk to the daemon APIs safely without XSS` |
| `triad/pwa/icons/icon.svg` | `triad/pwa/manifest.json`<br>`triad/pwa/index.html` | `where is the Triad PWA vector icon defined` |
| `triad/pwa/index.html` | `triad/pwa/app.css`<br>`triad/pwa/app.js`<br>`triad/pwa/manifest.json` | `what is the Triad PWA control plane shell HTML structure` |
| `triad/pwa/sw.js` | `triad/pwa/index.html`<br>`triad/pwa/manifest.json` | `how does the Triad PWA cache app shell assets and bypass auth JSON routes` |
| `triad/server.py` | `triad/triad_engine.py`<br>`triad/intent_engine.py`<br>`AGENTS.md` | `which port does the daemon listen on`<br>`which routes does it expose`<br>`how does a phone or mesh call it` |
| `triad/tests/test_phase5_pwa_integration.py` | `triad/server.py`<br>`triad/pwa/__init__.py`<br>`triad/pwa/index.html`<br>`triad/pwa/manifest.json` | `does the Triad server serve the installable PWA shell with strict CSP` |
| `triad/tests/test_server.py` | `triad/server.py` | `which routes are covered`<br>`how is the daemon started in tests` |
