# Changelog

## Unreleased

### Added

- Added Nimble live HLS authorization with one per-user playback limit across Nimble and Flussonic. Switching channels across servers can reuse the viewer's slot.
- Added debug events for authorization decisions, channel handoffs, and Nimble session cleanup without logging playback tokens or URLs.

### Fixed

- Preserved Flussonic-only channel switching when a viewer returns to a channel with a reused server session ID.
- Prevented Flussonic rechecks for a previous channel and stale Nimble cleanup responses from replacing or removing newer sessions.
- Kept live Nimble sessions counted after token deletion and when Nimble cannot confirm a disconnect.
- Fixed Nimble management authentication for session lookup and disconnect requests.

### Changed

- Use one exact callback IP per streaming server, with support for a shared IP. Both servers accept existing playback URLs without a signing secret or a player change.
- Read Nimble's channel name directly from the playback URL.

### Deployment

- Configure Nimble's management URL and one exact callback IP per media server, then apply the Alembic migrations. The two callback IPs can be the same. Existing playback URLs work with both servers. See the [Nimble setup](README.md#nimble-live-hls-authorization).
