# RuTV Auth Backend

A FastAPI playback authorization backend for Flussonic Media Server and Nimble Streamer with token access controls and shared per-user session limits.

See the [changelog](CHANGELOG.md) for changes and deployment notes. Flussonic-only playback works with existing URLs. Mixed playback requires the [Nimble setup](#nimble-live-hls-authorization).

## Features

- **Token-Based Authorization** - Token validation for Flussonic and opt-in Nimble live HLS
- **Concurrent Session Limiting** - Control maximum simultaneous streams per user with race condition prevention
- **Idempotent Rechecks** - Concurrent identical auth checks are handled as rechecks instead of failing
- **Access Control Lists** - IP whitelist and stream whitelist per token
- **Time-Based Validity** - Token validity periods with automatic expiration handling
- **Access Logging** - Comprehensive audit trail of all authorization attempts
- **PostgreSQL** - Async database access and transactional session admission
- **Background Tasks** - Automatic cleanup of expired sessions and old logs
- **RESTful Management API** - Full CRUD operations for tokens and sessions
- **Docker Ready** - Production-ready containerization with health checks

## Technology Stack

| Component | Technology |
|-----------|------------|
| Framework | FastAPI 0.115.5+ |
| Runtime | Python 3.12+ |
| ORM | SQLAlchemy 2.0+ (async) |
| Validation | Pydantic v2 |
| Server | Uvicorn (ASGI) |
| Package Manager | uv |
| Database | PostgreSQL |

## Quick Start

### Using Docker (Recommended)

```bash
# Copy environment template
cp .env.example .env

# Start PostgreSQL and apply migrations before starting the backend
docker compose up -d --wait db
docker compose run --rm auth-backend alembic upgrade head
docker compose up -d auth-backend

# View logs
docker compose logs -f auth-backend
```

The service will be available at http://localhost:8090

### Local Development

1. **Create virtual environment and install dependencies:**
```bash
uv venv
uv pip install -e .
```

2. **Activate virtual environment:**
```bash
# Windows
.venv\Scripts\activate

# Linux/Mac
source .venv/bin/activate
```

3. **Start PostgreSQL and apply the schema.** This example uses the PostgreSQL service from Docker Compose and a POSIX shell.
```bash
docker compose up -d --wait db
export database_url=postgresql://auth_user:auth_password@localhost:5433/auth_backend
alembic upgrade head
```

4. **Run the application:**
```bash
python -m app.main
```

Or with hot reload:
```bash
python -m uvicorn app.main:app --host 0.0.0.0 --port 8090 --reload
```

## Configuration

All configuration is done via environment variables. Copy `.env.example` to `.env` and customize:

### Database Settings

| Variable | Default | Range | Description |
|----------|---------|-------|-------------|
| `database_url` | `postgresql://auth_user:auth_password@db:5432/auth_backend` | - | PostgreSQL connection string (automatically selects the async driver) |
| `DB_POOL_SIZE` | `5` | 1-50 | Connection pool size |
| `DB_MAX_OVERFLOW` | `10` | 0-100 | Max overflow connections |
| `DB_POOL_TIMEOUT` | `30` | 5-300 | Pool connection timeout (seconds) |

### Auth & Session Settings

| Variable | Default | Range | Description |
|----------|---------|-------|-------------|
| `AUTH_DURATION` | `180` | 30-3600 | Flussonic session duration in seconds |
| `SESSION_CLEANUP_INTERVAL` | `60` | 10-600 | Interval in seconds for Flussonic expiry and Nimble reconciliation |

### Logging Settings

| Variable | Default | Options | Description |
|----------|---------|---------|-------------|
| `LOG_LEVEL` | `INFO` | DEBUG, INFO, WARNING, ERROR, CRITICAL | Console log level |
| `ENABLE_ACCESS_LOGS` | `true` | true/false | Log auth attempts to database |
| `LOG_RETENTION_DAYS` | `3` | 1-365 | Days to retain access logs |
| `LOG_CLEANUP_INTERVAL` | `3600` | 60-86400 | Log cleanup interval (seconds) |

### API Settings

| Variable | Default | Range | Description |
|----------|---------|-------|-------------|
| `API_HOST` | `0.0.0.0` | - | Server bind address |
| `API_PORT` | `8090` | 1024-65535 | Server port |
| `API_KEY` | (empty) | - | Optional API key for management endpoints |

## API Endpoints

### Playback Authorization Callbacks

**`GET/POST /auth`** - Main authorization endpoint called by Flussonic

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `name` | string | Yes | Stream name (1-255 chars) |
| `ip` | string | Yes | Client IP address |
| `token` | string | Yes | Authorization token |
| `proto` | string | No | Protocol (hls, rtmp, rtsp, etc.) |
| `session_id` | string | No | Flussonic session ID |
| `request_type` | string | No | `new_session` or `update_session` |
| `qs` | string | No | Original playback query. Must carry `playback_attempt` for a new session in mixed mode. |

**Success Response (HTTP 200):**
```
Headers:
  X-UserId: user-001
  X-Max-Sessions: 2
  X-AuthDuration: 180
```

**Failure Response (HTTP 403):**
```json
{
  "error": "access_denied",
  "reason": "max_sessions_reached",
  "message": "Human-readable error message",
  "user_id": "user_id_if_found"
}
```

**`POST /auth/nimble`** accepts a JSON callback with `url`, `ip`, `session_id`, and `session_type`. It returns HTTP 200 with a JSON `return_code` of 200 for allow or 403 for deny. See the [mixed playback configuration](#nimble-live-hls-authorization).

### Health & Info Endpoints (Public)

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | Service info and endpoint list |
| `/health` | GET | Health check (returns `{"status": "healthy"}`) |
| `/stats` | GET | Counted playback slots and active tokens |

### Token Management API (Protected*)

*Requires `X-API-Key` header if `API_KEY` is configured.

RuTV Middleware calls this API to sync playback tokens. For tokens it manages,
`user_id` is the RuTV Middleware user ID as a string.

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/tokens` | POST | Create new token |
| `/api/tokens` | GET | List tokens (supports `status`, `skip`, `limit` params) |
| `/api/tokens/{id}` | GET | Get token by ID |
| `/api/tokens/{id}` | PATCH | Update token |
| `/api/tokens/{id}` | DELETE | Delete token and its Flussonic session records. Nimble sessions stay counted until playback ends. |

### Session Management API (Protected*)

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/sessions` | GET | List session records by provider (supports `user_id`, `skip`, `limit`) |
| `/api/sessions/user/{user_id}` | GET | Get active session records for a user |
| `/api/sessions/{id}` | DELETE | Terminate specific session |
| `/api/sessions/cleanup` | POST | Expire Flussonic records and reconcile Nimble playback |

### Access Logs API (Protected*)

*Requires `X-API-Key` header if `API_KEY` is configured.

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/access-logs` | GET | Query access logs (supports `user_id`, `token`, `stream_name`, `client_ip`, `protocol`, `result`, `reason`, `start_time`, `end_time`, `skip`, `limit`) |

## Flussonic Configuration

Add to `/etc/flussonic/flussonic.conf`:

```
auth_backend myauth {
  backend http://your-server:8090/auth;
}

stream mystream {
  url http://source-stream;
  auth myauth;
}
```

## Nimble live HLS authorization

Set `NIMBLE_MANAGEMENT_URL` to the private native API base URL for one Nimble server. Set `NIMBLE_CALLBACK_NETWORKS` and `FLUSSONIC_CALLBACK_NETWORKS` to the comma-separated callback source CIDRs for each server. Set `NIMBLE_MANAGEMENT_TOKEN` if the native API uses a token. If a proxy forwards callbacks, configure Uvicorn to trust forwarded addresses only from that proxy. Mixed playback also requires `PLAYBACK_ATTEMPT_SECRET`, shared with the RuTV component that signs playback attempts. Mixed playback is disabled by default.

In WMSPanel under **Control → API setup → Servers push API**, configure the server's **Auth handler URL** as `https://your-auth-backend/auth/nimble`, select the protected application, and disable **Allow by default**. The supported live HLS URL shape is `/app/channel/playlist.m3u8?token=...`. The stream key defaults to `channel`. Set `NIMBLE_STREAM_NAME_WITH_APP=true` if RuTV keys that app's channels as `app/channel`.

Run `alembic upgrade head` before starting the updated application. Before enabling mixed playback, the RuTV playback flow must append a signed `playback_attempt=<sequence>.<signature>` when a channel is selected. Use an increasing positive 64-bit integer per playback token, retain it for retries, and allocate a new value for each selection. The signature is the lowercase hex HMAC-SHA256 of the compact UTF-8 JSON array `[sequence, token, canonicalStreamName]` using `PLAYBACK_ATTEMPT_SECRET`. Flussonic must forward the parameter in `qs`. Mixed mode requires the marker on fresh playback. An unsigned Flussonic recheck can refresh a matching active legacy record until an ordered attempt takes over.

On staging, verify marker forwarding, viewer IP and token consistency across both servers, Nimble callback IDs against `/manage/sessions`, and rapid switches back to the original channel. Tune `NIMBLE_STARTUP_GRACE` from the delay observed before a new authorization appears in the native API.

Set `LOG_LEVEL=DEBUG` to trace callback rejections, stale ordering, pending handoffs, committed authorization decisions, Nimble management responses, and reconciliation outcomes. Correlate events with the shortened callback key and playback sequence. Nimble also logs its numeric native session ID. These events omit tokens, signatures, and playback URLs.

## Usage Examples

### Create a Token

```bash
curl -X POST http://localhost:8090/api/tokens \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your-api-key" \
  -d '{
    "token": "secure-token-123",
    "user_id": "user-001",
    "status": "active",
    "max_sessions": 2,
    "valid_from": "2024-01-01T00:00:00",
    "valid_until": "2024-12-31T23:59:59",
    "allowed_ips": ["192.168.1.100", "192.168.1.101"],
    "allowed_streams": ["stream1", "stream2"],
    "meta": {"region": "us-east", "plan": "premium"}
  }'
```

### Test Authorization

```bash
curl -v "http://localhost:8090/auth?name=stream1&ip=192.168.1.100&token=secure-token-123&proto=hls"
```

### List Active Tokens

```bash
curl -H "X-API-Key: your-api-key" \
  "http://localhost:8090/api/tokens?status=active&limit=50"
```

### Update Token

```bash
curl -X PATCH http://localhost:8090/api/tokens/1 \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your-api-key" \
  -d '{
    "status": "suspended",
    "max_sessions": 1
  }'
```

### View Active Sessions

```bash
curl -H "X-API-Key: your-api-key" \
  "http://localhost:8090/api/sessions?user_id=user-001"
```

### Terminate Session

```bash
curl -X DELETE -H "X-API-Key: your-api-key" \
  http://localhost:8090/api/sessions/123
```

### Query Access Logs (API)

```bash
curl -H "X-API-Key: your-api-key" \
  "http://localhost:8090/api/access-logs?user_id=user-001&start_time=2024-01-01T00:00:00&end_time=2024-01-31T23:59:59"
```

### Query Access Logs (DB)

```bash
psql "$database_url" -c \
  "SELECT timestamp, user_id, stream_name, client_ip, result, reason \
   FROM access_logs ORDER BY timestamp DESC LIMIT 20;"
```

## Project Structure

```
auth-backend/
├── app/
│   ├── __init__.py
│   ├── main.py               # FastAPI application with lifespan context
│   ├── config.py             # Pydantic settings (environment variables)
│   ├── routes.py             # All API routes (auth, tokens, sessions)
│   ├── enums.py              # TokenStatus, AccessResult enums
│   ├── exceptions.py         # Custom exception classes
│   ├── logging.py            # Logging configuration
│   ├── mappers.py            # ORM to schema conversion
│   │
│   ├── models/               # SQLAlchemy ORM models
│   │   ├── __init__.py
│   │   ├── token.py          # Token model with JSON fields
│   │   ├── session.py        # ActiveSession model
│   │   └── log.py            # AccessLog model
│   │
│   ├── services/             # Business logic layer
│   │   ├── __init__.py
│   │   ├── nimble.py         # Nimble callback and management API
│   │   ├── token_service.py  # Token CRUD operations
│   │   ├── session_service.py # Session management and cleanup
│   │   ├── validation.py     # Core authorization logic
│   │   └── access_log_service.py # Access logging service
│   │
│   ├── schemas/              # Pydantic v2 request/response schemas
│   │   ├── __init__.py
│   │   ├── auth.py           # Auth endpoint schemas
│   │   └── management.py     # Token and session management schemas
│   │
│   └── utils/                # Utility functions
│       ├── __init__.py
│       └── session_id.py     # Session ID generation (SHA256)
│
├── alembic/                  # PostgreSQL schema migrations
├── tests/                    # PostgreSQL integration tests
├── .env                      # Environment variables (gitignored)
├── .env.example              # Environment template with documentation
├── .gitignore                # Git ignore patterns
├── .dockerignore             # Docker build ignore patterns
├── pyproject.toml            # Project configuration (dependencies, build)
├── uv.lock                   # Dependency lock file
├── Dockerfile                # Docker image definition
├── docker-compose.yml        # Docker Compose configuration
└── README.md                 # This file
```

## Architecture

### Layered Design

```
┌─────────────────────────────────────────────┐
│                 Routes Layer                 │
│     (FastAPI endpoints, request handling)    │
├─────────────────────────────────────────────┤
│                Services Layer                │
│  (Business logic, validation, operations)    │
├─────────────────────────────────────────────┤
│                 Models Layer                 │
│      (SQLAlchemy ORM, database schema)       │
├─────────────────────────────────────────────┤
│              Database (Async)                │
│                 (PostgreSQL)                 │
└─────────────────────────────────────────────┘
```

### Database Models

**Token** - Authentication tokens with configuration
- Unique token string with user association
- Status management (active, suspended, expired)
- Concurrent session limits (1-100)
- Time-based validity (valid_from, valid_until)
- IP whitelist (JSON array)
- Stream whitelist (JSON array)
- Custom metadata (JSON object)

**ActiveSession** records the provider, stream, viewer, and session timestamps. Nimble records can remain after token deletion so playback keeps counting until it ends. Flussonic records expire by time.

**PlaybackOrder** records the latest approved sequence for a token and viewer IP so delayed callbacks cannot undo a channel switch.

**AccessLog** - Audit trail
- All authorization attempts (allowed/denied)
- User, stream, IP, protocol tracking
- Denial reasons for debugging
- Automatic cleanup based on retention policy

### Authorization Flow

1. Flussonic calls `/auth` with query parameters. Nimble calls `/auth/nimble` with JSON containing the playback URL, viewer IP, and session details.
2. Backend validates token (existence, status, validity period)
3. Checks access control (IP whitelist, stream whitelist)
4. Applies the lowest valid token limit for the user under a per-user PostgreSQL transaction lock.
5. Returns Flussonic's status and headers or Nimble's JSON `return_code`.

### Session Counting Rules

- Same `stream_name` + same `ip` + same `token` counts as one playback slot, even if two streaming-server sessions exist.
- Same `ip` + same `token` + different `stream_name` => old session is replaced (channel switch behavior)
- Concurrent identical auth requests are handled idempotently (resolved as `session_recheck`)
- Important: without an upstream device identifier, multiple devices behind the same public IP can be merged by channel-switch replacement.
- Flussonic renews its sessions on recheck. Nimble remains counted until its native API confirms the session ended or a channel switch replaces it. A channel switch assumes the player stops the previous stream.
- Deleting a token denies new auth attempts. Existing Nimble playback remains counted until reconciliation confirms it ended. A manual Nimble session deletion asks Nimble to disconnect the playback before freeing the slot.

## API Security

### Enabling API Key Protection

1. Generate a secure key:
```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

2. Add to `.env`:
```bash
API_KEY=your-generated-key
```

3. Include in requests:
```bash
curl -H "X-API-Key: your-generated-key" http://localhost:8090/api/tokens
```

**Note:** Set `FLUSSONIC_CALLBACK_NETWORKS` to restrict `/auth` to Flussonic. Mixed playback requires callback allowlists for both servers.

## Docker

### Building

```bash
docker build -t flussonic-auth-backend:latest .
```

### Running

```bash
docker compose up -d --wait db
docker compose run --rm auth-backend alembic upgrade head
docker compose up -d auth-backend
```

### Docker Compose Features

- Automatic restart (unless-stopped)
- Volume persistence for database
- Health check with 30s interval
- Environment variable configuration

## Troubleshooting

### Database Issues

Check PostgreSQL connectivity and the applied migration.
```bash
docker compose ps db
docker compose run --rm auth-backend alembic current
```

### Port Already in Use

Change the port in `.env`:
```bash
API_PORT=8091
```

### Connection to Flussonic

1. Check firewall rules
2. Verify URL in Flussonic config matches deployment
3. Test health endpoint: `curl http://localhost:8090/health`
4. Check logs with `docker compose logs -f auth-backend`.

### Session Limit Issues

If users report "max sessions reached" unexpectedly:
1. Check current sessions: `GET /api/sessions?user_id=USER_ID`
2. Flussonic sessions expire after `AUTH_DURATION` seconds without a recheck. Nimble sessions remain counted if the management API cannot confirm they ended.
3. Trigger a cleanup with `POST /api/sessions/cleanup` and look for the reconciliation events in the backend logs.

## API Documentation

Interactive documentation is available at:
- **Swagger UI:** http://localhost:8090/docs
- **ReDoc:** http://localhost:8090/redoc

## Development

### Code Style

- Full type hints using Python 3.12+ syntax (`T | None`, `list[str]`)
- Async/await throughout for high concurrency
- Pydantic v2 for validation
- SQLAlchemy 2.0 with `Mapped` type hints

### Testing

Create a disposable PostgreSQL database and run `alembic upgrade head` against it. Set `AUTH_NIMBLE_TEST_DATABASE` to that PostgreSQL URL, then run `uv run --with httpx python -m unittest discover -s tests`.

## License

MIT License
