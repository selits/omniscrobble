# CQ-028 media identity

**Status:** Implemented and in review on `chore/code-quality-baseline`.

## Matching media

Reconciliation and media-server mirroring use the same comparison rules.
Provider IDs are scoped by provider and media kind. A string and its integer
representation can agree, and IMDb IDs are compared case-insensitively.
Conflicting shared IDs or multiple matching records make the result ambiguous.
An ambiguous match is excluded from automatic actions.

When no provider ID matches, the fallback needs one unique normalized title
and release year. The match also requires season and episode numbers for an
episode, including season zero for specials. Matching tolerates case and
whitespace differences. A trailing parenthesized or bracketed release year can
supply missing metadata. An explicit year takes precedence when the suffix
disagrees. Trakt show payloads use the same release-year parser.

Server episode reads keep item IDs separate from series IDs. When the episode
results have a parent key but lack series IDs, Plex, Jellyfin, and Emby can
fetch parent metadata once per library section. If the server supplies
neither a stable series ID nor its title and year, the episode is excluded
from reconciliation. Tracker episode history groups the resulting payload by
series identity, so remakes with the same title can remain separate.

Trakt/TMDb rating reconciliation requires a movie or show type and a TMDb
ID. Repeated IDs on either side are considered ambiguous. Simkl and TMDb
conflicts remain scoped to their respective tracker pairs.

## Sources, accounts, and playback

- A native media reference needs a service, server instance, and item ID
  to act as a cross-record key. Identical native values from different
  services or server instances do not identify the same item.
- Plex webhooks supply the server UUID, account ID, and player UUID when
  available. Jellyfin webhooks can supply a server, user, and device ID.
  MediaBrowser payloads can also provide an explicit play-session ID.
  [Plex webhook fields](https://support.plex.tv/articles/115002267687-webhooks/).
  [Jellyfin webhook fields](https://github.com/jellyfin/jellyfin-plugin-webhook#readme).
- A strong playback reference needs the server instance, upstream account,
  and explicit session ID. The app still routes tracker credentials by its
  local profile name. The scoped playback key is opaque in dashboard
  responses.
- Without an explicit session ID, playback uses a source and account scoped
  player slot. The legacy slot can carry position or completion only with
  consistent media evidence. It can use matching media names and running
  time within that exact slot when identifiers are missing. A stop without a
  device can use a single match in the same source and account, using native
  or catalog evidence. A late stop for a different item leaves the current
  slot intact.
- Echo suppression scopes cache entries by media-server service and
  identifier namespace. It uses the configured destination type because the
  write APIs do not identify the account or server instance of a later echo.
  Multiple instances of the same service remain indistinguishable at that
  boundary.

## Anime mappings and legacy records

Anime resolution keeps explicit AniList, MAL, and Kitsu IDs separate in the
cache. Discovery requires matching catalog evidence with either an explicit
MAL ID or the returned title and release year. Earlier unverified cache
entries can be resolved again. Episode numbers stay in the source numbering
scheme. The change does not infer absolute anime numbering across seasons.

Existing queue payloads and activity records remain readable. Identity
projection uses source facts when supplied and leaves missing account,
instance, or session facts unknown. These rules do not rebuild stored
provider requests.

## Verification

| Check | Result |
| --- | --- |
| Focused tests | 209 passed across identity, reconciliation, playback, anime, and operation projection |
| Full seeded suite on Python 3.14.10 (`20261130`) | 1,237 passed, 32 skipped in 134.92 seconds |
| Statement coverage | 83.77% overall and 97.44% for `app/media_identity.py` |
| OpenAPI and demo | 163 operations and 140 paths match the baseline. The generated demo matches after normalizing synthetic timestamps. |
| Quality | Ruff, scoped mypy, formatting, Markdown lint, dashboard bundle verification, and Gitleaks passed. |

WebKit skipped 31 cases because host dependencies were unavailable. Chromium
covered one skipped duplicate mobile case. The GitHub matrix is pending.

The subsequent [CQ-029 cleanup](MAINTENANCE_CLEANUP.md) documents reachability and dependency checks.
