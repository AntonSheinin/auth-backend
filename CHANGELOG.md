# Changelog

## Unreleased

### Added

- Added opt-in Nimble live HLS authorization with one per-user playback limit across Nimble and Flussonic. Switching channels across servers can reuse the viewer's slot.
- Added debug events for authorization decisions, channel handoffs, and Nimble session cleanup without logging playback tokens, signatures, or URLs.

### Fixed

- Preserved Flussonic-only channel switching when a viewer returns to a channel with a reused server session ID.
- Prevented older signed playback attempts and stale cleanup responses from replacing or removing newer sessions.
- Kept live Nimble sessions counted after token deletion and when Nimble cannot confirm a disconnect.

### Deployment

- Apply the Alembic migrations before starting the updated backend. Mixed playback remains disabled until RuTV issues signed, increasing playback attempts and both media servers forward them. See the [Nimble setup and staging checks](README.md#nimble-live-hls-authorization).
