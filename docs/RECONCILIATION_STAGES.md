# CQ-027 reconciliation stages

**Status:** Implemented and in review on `chore/code-quality-baseline`.

| Stage | Server–Trakt | Tracker–tracker |
| --- | --- | --- |
| Retrieve | `reverse_sync_manager.py` reads Trakt watched lists and ratings, then scans media-server sections one at a time. | `cross_tracker_sync.py` reads Trakt and Simkl watches and movie ratings. A separate Trakt/TMDb comparison reads account ratings for movies and TV shows. |
| Normalize and match | `server_reconciliation.py` builds separate movie and episode indices for history and ratings. | `tracker_reconciliation.py` normalizes grouped Simkl results, indexes history, and compares ratings. |
| Classify or resolve | Watched discrepancies take precedence over rating mismatches. | History can flow both ways. Competing movie ratings can be selected manually or resolved by source or timestamp. |
| Check policy | The preview and apply path use the same destination and media checks. Blocked preview rows include a reason. | The scan and diff endpoints return eligible rows. The worker checks policy again before each batch and after the pacing delay for each TMDb write. |
| Execute and report | Apply executes the saved preview or selected cached rows and reports each succeeded, failed, or skipped action. | The worker sends provider-specific batches, tracks counts, and records successful conflict decisions in bounded provenance. |

A server preview copies its proposed rows, including identifiers, before
returning the short-lived preview ID. Changing the server settings or starting
a new scan invalidates earlier preview IDs, including when that scan fails or
is cancelled.
Live apply rejects demo preview IDs. Demo scan and apply use synthetic results
without replacing the live discrepancy cache or progress.

Watched reconciliation requires the source metadata needed by current media
rules. A target server's library and path cannot establish where a Trakt
viewing happened. Held viewing rows are omitted from diffs and identified
only by a generic reason in previews. Apply rechecks the decision before
writing, including after a media server looks up its target account.

Trakt watch retrieval reads every advertised page and rejects a partial scan
or missing pagination metadata. Trakt and TMDb verify advertised item totals.
Ratings and Simkl collection reads propagate
authentication, provider, and malformed-response failures. TMDb rated-list
reads validate each page before returning a snapshot. Failed refreshes remove
cached actions for the affected tracker pair, while independently completed
pairs remain usable. Movie runtimes from full Trakt and Simkl responses support the
duration rule. The provider lists remain aggregate input. When an
occurrence-level guard is active, those lists cannot establish the original
account and session of each individual watch.
[Trakt watched API](https://github.com/trakt/trakt-api/discussions/775) ·
[Simkl sync API](https://api.simkl.org/guides/sync).

## Provider and identity limits

- **Media servers and Trakt.** Watched state is binary. Trakt play counts
  greater than zero and the server's watched flag classify completion. Writes
  do not reconstruct prior play counts, original watch timestamps, or resume
  positions. Policy can only use duration, library, and path metadata supplied
  with a discrepancy.
- **Media server to media server (`mode="server_to_server"`).** Direct Plex,
  Jellyfin, and Emby reconciliation runs without Trakt authentication or enabled
  cloud trackers. Movies match strictly by IMDb, TMDb, or TVDB ID; episodes
  match strictly by series IMDb/TMDb/TVDB ID (or episode ID) plus season and
  episode coordinates. Title-only rows, conflicting external IDs, and duplicate
  copies on either server are skipped as ambiguous. Watched discrepancies take
  precedence over rating mismatches, and reconciliation never clears a watched
  flag on either server. When both servers carry different ratings, the source
  server wins (`target → source` applies only when the source is unrated).
  Jellyfin and Emby operate on each server's configured or default single user
  account (not per-household profiles), and `set_user_rating` confirms numeric
  `Rating`/`UserRating` persistence in HTTP 200 responses (or accepts HTTP 204)
  rather than falling back to binary likes or reporting silent no-ops as
  succeeded. `_reconciliation_media` passes `show_year` and `show_ids` into
  `EligibilityPolicy` for both Server–Trakt and Server–server modes. Preview,
  apply, `EligibilityPolicy`, Incognito holds, and destination
  `LoopPreventionManager` echo suppression follow the same write-boundary
  recheck contract as Server–Trakt mode.
- **Server matching.** Movies use IMDb or TMDb IDs, or a unique title and
  release year. Episodes need known numbering and a series match. The
  provider-specific reads keep episode and series IDs separate.
- **Trakt and Simkl.** History payloads forward watch timestamps when the
  source row supplies one. The scan compares watched state and movie ratings.
  A Simkl completed-show marker can suppress missing-episode proposals toward
  Simkl. It cannot supply missing episode numbers for writes toward Trakt.
  Scans do not infer episode ratings, repeat counts, or playback progress.
  They only request Trakt movie ratings for the Trakt–Simkl comparison.
- **Trakt and TMDb.** Ratings use the movie or show type and an exact TMDb ID.
  A rating on one side can be copied by ID. Fractional values sent to Trakt
  round half upward and clamp to 1–10. The account-rated lists provide no
  history or resume data for this workflow.
- **Ambiguity.** Reconciliation omits ambiguous matches. Duplicate candidates,
  contradictory IDs, and a bare title cannot establish a match. The preview
  flags rows without stable IDs for review. Simkl and TMDb rating conflicts
  stay scoped to their own tracker pair. The newest policy requires two
  parseable, unequal timestamps. TMDb can supply `created_at` when
  `rated_at` is missing. [Media identity contracts](MEDIA_IDENTITY.md).
- **Batch outcomes.** The provider response must confirm the requested batch
  before actions are cleared or provenance is recorded. A partial or unmatched
  response leaves the batch unresolved. An unconfirmed history batch is removed
  from the executable cache and requires a new scan before retry. This lets the
  comparison account for watches the provider already accepted.
- **Reviewed scan.** Live cross-tracker apply requires the scan ID from the
  comparison the user reviewed. Relinking an account invalidates its previous
  scan, while an OAuth refresh for the same account preserves it. An uncertain
  server-to-Trakt history write also requires a new scan before retry.

See the [reconciliation API](API.md) for endpoint authorization and response
formats.

## Verification

| Check | Result |
| --- | --- |
| Before and after comparison | 68 discrepancy rows matched across nine scenarios, including Plex, Jellyfin, and Emby apply results and write payloads |
| Focused tests | 51 passed, including preview eligibility, demo isolation, provider-specific rating conflicts, and revalidation during TMDb pacing |
| Full seeded suite on Python 3.14.10 (`20261130`) | 1,231 passed, 32 skipped in 134.08 seconds |
| Statement coverage | 83.38% overall and 96.03% for the result normalizer |
| Default OpenAPI and static demo | 163 operations, 140 paths, and 43 schemas match the baseline. The generated demo matches after normalizing synthetic timestamps. |
| Quality | Ruff, scoped mypy, formatting, Markdown lint, dashboard bundle check, and Gitleaks passed. |

Chromium and Firefox ran their dashboard cases. WebKit skipped 31 cases
because host dependencies were unavailable. One duplicate mobile case was
skipped because Chromium covers it. The suite emits resource warnings on
Python 3.14. The GitHub matrix is pending.
