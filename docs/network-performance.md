# Network performance

The served match, spectator, social and shared page-loading paths now avoid
several unnecessary downloads and requests. These are local measurements, not
a guarantee of production latency or zero lag on every connection.

## Measured changes

| Check | Before | After |
| --- | ---: | ---: |
| Six bundled font files | 630,888 bytes TTF | 201,592 bytes WOFF2 (68% smaller) |
| Play hub cold static transfer in Chromium | 631,022 bytes | 244,832 bytes |
| Play hub subsequent navigation static transfer | — | 300 bytes |
| Representative online game payload, 30 undo snapshots and 30 events | 16,168 bytes | 4,347 bytes (73% smaller) |
| Conversation-list reads per Messages refresh | 2 | 1 |

The browser measurement uses a 375×812 viewport, 100 ms emulated latency,
200,000 bytes/s download and 100,000 bytes/s upload against isolated local Flask.
The warm result is a second navigation in the same browser context; it excludes
HTML and API traffic. No response compression or production CDN is assumed.
The font conversion retains all original glyph maps and horizontal metrics;
the original TTF files remain as build inputs. All six faces also load in Chromium.

## Implementation

- `services/static_assets.py` versions Jinja static URLs by file content.
  Matching versions and verified content-hashed WOFF2 names are immutable;
  bare or stale URLs revalidate through ETag, and static errors are not cached.
  Hashes are cached by file metadata with a bounded per-process cache.
- Shared font stylesheets are linked directly from the document, eliminating
  nested CSS imports and duplicate font-sheet URLs. Fonts use `font-display:swap`.
  `tools/compress_fonts.py` reproduces the WOFF2 assets with developer-only
  FontTools/Brotli; deployment requires no additional Python package.
- `AgentSoccerRequests.poll` serializes reads, waits after completion, backs off
  after failures and cancels hidden/offline/pagehide work. It refreshes on return
  and supports bfcache restoration without duplicating the initial request.
  Shared JSON cancellation covers both fetch and body decoding.
- Messages reuse conversation data for badges; inactive chat panes pause reads;
  obsolete player searches are canceled. The GIF gallery starts downloading
  only when opened. Heartbeats are bounded and pause with the page.
- Live boot and replay no longer await cosmetic settings. Catalogs and setup
  have bounded loading; startup failures expose a read-only reload action and
  do not automatically repeat a possibly committed reset. Local period/state
  refreshes are bounded too.
- Online responses omit undo snapshots and server-only fields, preserving event
  metadata, legacy event trajectories and current/catch-up move trajectories.
  Initial room joins snap to the authoritative roster and skip unused historical
  replay batches. Serialization does not mutate the stored game.
- Spectator state/chat use bounded sequential polling and failure backoff.
  Chat retains at most 180 displayed rows. Loss-review selection changes cancel
  obsolete detail/comparison/playback requests and prevent duplicate simulations.

## Verification

```powershell
node --test tests/frontend/*.mjs
python tools/run_tests.py
python tools/browser/verify_network_experience.py
python tools/browser/verify_network_boot.py
python tools/browser/verify_spectator_network.py
python tools/browser/verify_online_reliability.py
python tools/browser/verify_social_features.py
python tools/browser/verify_player_lists.py
python tools/browser/verify_2d.py
```

The network browser checks use isolated accounts and fixture chat data. They
cover hung bodies, delayed cosmetic responses, offline/hidden transitions,
cache reuse, catalog retry, loss-review races and room recovery. They never send
messages to real accounts. Backend regressions cover cache invalidation and
online payload compatibility, including unchanged stored snapshots.

Final checks: 1,445 backend tests passed (4 skipped), 124 JavaScript tests passed,
13 network/cache browser checks, 16 boot checks, 26 spectator network checks,
41 online reliability checks, 51 social checks, 34 player-list checks and 89
served 2D gameplay/replay checks passed. Browser checks reported no JavaScript exceptions.

## Scope and remaining constraints

This pass does not change physics playback or increase the AI decision budget.
Existing online mutations retain their explicit synchronization protocol and
are never automatically resubmitted after a lost response.

Legacy local kick/reset/AI POSTs and several workshop/account actions still use
their existing request lifecycle. A blanket timeout/retry replacement would be
unsafe for local moves: the server could commit after a client timeout. A future
conversion should add server-side command identity/serialization and reconcile
the command outcome before re-enabling a second kick. Production proxy
compression, hosting cold starts and Redis/Supabase latency were not measured
here; they remain deployment concerns rather than demonstrated speedups.

## Primary references

- [MDN Page Visibility API](https://developer.mozilla.org/en-US/docs/Web/API/Page_Visibility_API): pause unnecessary background polling.
- [web.dev web-font loading](https://web.dev/articles/optimize-webfont-loading): early font discovery, swap rendering and caching.
- [FontTools WOFF2 documentation](https://fonttools.readthedocs.io/en/stable/ttLib/woff2.html): compress existing OpenType/TrueType fonts into WOFF2.
- [Chrome web performance guidance](https://developer.chrome.com/docs/modern-web-guidance/guides/performance/performance): immutable caching for versioned assets.
