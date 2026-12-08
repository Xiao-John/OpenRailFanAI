# Project execution constraints

Before UI or product work, read [UI design boundaries](docs/ui-design-boundaries.md).

- Active targets: **Android Main** (Jetpack Compose) + **Python 3.12 Backend** (+ retained WebUI). **iOS is paused** — do not spend effort maintaining iOS.
- Offline data (`dict.db`) updates are decoupled from App releases (`data-YYYYMMDD[-N]` tags vs `vX.Y.Z` tags).
- Never commit API keys, cookies, or local credentials.
