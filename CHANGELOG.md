# CHANGELOG

<!-- version list -->

## v0.10.1 (2026-12-27)

### Bug Fixes

- **ytm**: Build a new playlist when the signed-in account doesn't own the old one
  ([#8](https://github.com/jamiebclark/playlistr/pull/8),
  [`cb44312`](https://github.com/jamiebclark/playlistr/commit/cb443120d6ef65940f9e917290a181e22dbb769a))


## v0.10.0 (2026-12-13)

### Features

- **ui**: Follow Lidarr downloads on the list page
  ([#7](https://github.com/jamiebclark/playlistr/pull/7),
  [`1bef2ec`](https://github.com/jamiebclark/playlistr/commit/1bef2ec0f76e47c67e0471465cb6c8779f750ffc))


## v0.9.0 (2026-12-13)

### Features

- **ui**: Show what Lidarr already has on each row of a list
  ([#6](https://github.com/jamiebclark/playlistr/pull/6),
  [`bb954e2`](https://github.com/jamiebclark/playlistr/commit/bb954e280394f4fd4a6bce017138db1bf4b91f69))


## v0.8.0 (2026-12-13)

### Features

- **ui**: Send a single kept album to Lidarr and say what's already downloaded
  ([#5](https://github.com/jamiebclark/playlistr/pull/5),
  [`ec45b88`](https://github.com/jamiebclark/playlistr/commit/ec45b889c152ea4e9786737c2022323ba61e5f4c))


## v0.7.1 (2026-12-12)

### Bug Fixes

- **ui**: Make the next step and each button's effect clearer
  ([#4](https://github.com/jamiebclark/playlistr/pull/4),
  [`2cb140e`](https://github.com/jamiebclark/playlistr/commit/2cb140ed8edc5800ce23775cb9896ac71ece8ec5))


## v0.7.0 (2026-12-12)

### Features

- **lidarr**: Send kept albums to Lidarr ([#3](https://github.com/jamiebclark/playlistr/pull/3),
  [`4538e1b`](https://github.com/jamiebclark/playlistr/commit/4538e1b5838fdd1e761097a5a870445ec6f2b69b))


## v0.6.0 (2026-12-12)

### Features

- Setup page for the music services, and choosing Plex libraries
  ([#2](https://github.com/jamiebclark/playlistr/pull/2),
  [`e70bed4`](https://github.com/jamiebclark/playlistr/commit/e70bed4b2c8043efb1bba57ab907100e54cc5105))

- **plex**: Choose which music libraries are searched
  ([#2](https://github.com/jamiebclark/playlistr/pull/2),
  [`e70bed4`](https://github.com/jamiebclark/playlistr/commit/e70bed4b2c8043efb1bba57ab907100e54cc5105))

- **ui**: Group the music service pages under one Setup page
  ([#2](https://github.com/jamiebclark/playlistr/pull/2),
  [`e70bed4`](https://github.com/jamiebclark/playlistr/commit/e70bed4b2c8043efb1bba57ab907100e54cc5105))


## v0.5.0 (2026-12-12)

### Bug Fixes

- **plex**: Load the album list right after the server boots
  ([#1](https://github.com/jamiebclark/playlistr/pull/1),
  [`d2cc6ca`](https://github.com/jamiebclark/playlistr/commit/d2cc6ca322fd162cd92f9f6f9b648a8fb026d716))

### Documentation

- Add setup, usage and troubleshooting guides
  ([`2af6164`](https://github.com/jamiebclark/playlistr/commit/2af6164adadff096b9a708134131b954db4c1897))

- Cover Spotify and Plex in setup, usage and troubleshooting
  ([#1](https://github.com/jamiebclark/playlistr/pull/1),
  [`d2cc6ca`](https://github.com/jamiebclark/playlistr/commit/d2cc6ca322fd162cd92f9f6f9b648a8fb026d716))

### Features

- Match and build playlists on Spotify and Plex as well as YouTube Music
  ([#1](https://github.com/jamiebclark/playlistr/pull/1),
  [`d2cc6ca`](https://github.com/jamiebclark/playlistr/commit/d2cc6ca322fd162cd92f9f6f9b648a8fb026d716))


## v0.4.0 (2026-12-12)

### Features

- Keep, ignore or accept many albums at once
  ([`e0e6160`](https://github.com/jamiebclark/playlistr/commit/e0e616082b187aac277dc8a898a435cb22a7d162))


## v0.3.1 (2026-12-12)

### Bug Fixes

- **mcp**: Refuse to start with the example PUBLIC_URL
  ([`8ac9ca8`](https://github.com/jamiebclark/playlistr/commit/8ac9ca8f8668949b6ccc8deb50791cfead12f466))


## v0.3.0 (2026-12-12)

### Continuous Integration

- Update uv.lock's project version in the release commit
  ([`1ada59d`](https://github.com/jamiebclark/playlistr/commit/1ada59dd69e71c6d8ecb3fa7643d0e87ef565d67))

### Features

- **ytm**: Connect YouTube Music from the web UI instead of a browser.json file
  ([`37e17d1`](https://github.com/jamiebclark/playlistr/commit/37e17d187387ed554a17f31336a988f55ed37c2f))


## v0.2.1 (2026-12-12)

### Bug Fixes

- **docker**: Explain the fixed-user cause when the data dir isn't writable
  ([`cde51bb`](https://github.com/jamiebclark/playlistr/commit/cde51bb9d3b29249d426c52e23d1faf6595e5ded))


## v0.2.0 (2026-12-12)

### Features

- **docker**: Run as PUID/PGID and take ownership of the data dir on start
  ([`6b0887d`](https://github.com/jamiebclark/playlistr/commit/6b0887d3421a043cb3337fc6417b9f7f99a28c85))


## v0.1.1 (2026-12-12)

### Bug Fixes

- **db**: Fail with a clear message when the data dir isn't writable
  ([`4e1a23b`](https://github.com/jamiebclark/playlistr/commit/4e1a23b3ccc2e35bdd47950571273aaabda65ba8))

### Continuous Integration

- Make commit-message checker executable and call it via sh
  ([`0405b30`](https://github.com/jamiebclark/playlistr/commit/0405b30bcf4d87a8095defce3e732d6d57f774f9))

- Release with python-semantic-release and enforce conventional commits
  ([`18c39a3`](https://github.com/jamiebclark/playlistr/commit/18c39a306115a21728bea750273a34cb71f07e85))


## v0.1.0 (2026-12-12)

- Initial Release
