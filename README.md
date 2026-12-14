# Code Agent Application

A configurable proxy application designed to route and manage requests across multiple LLM (Large Language Model) vendors.

## Installation

For detailed server installation instructions, see [INSTALL.md](INSTALL.md).

## Development

### Prerequisites

- Docker and Docker Compose
- Python 3.13 (for local development)
- uv package manager

### Useful commands

1. Install venv
    ```shell
    make install
    ```
2. Generate secrets for environment setup
   ```shell
   make secrets
   ```
3. Format changes
   ```shell
   make format
   ```
4. Lint changes 
   ```shell
   make lint
   ```
5. Run tests 
   ```shell
   make test
   ```

### ARM64 Docker images

The Dockerfile supports `linux/amd64` and `linux/arm64`. Build local ARM64
images with Docker Buildx:

```shell
make build-arm64
```

This command loads single-platform images into the local Docker image store as
`code-agent:arm64` and `code-agent:test-arm64`. It requires Docker Buildx. On
an x86_64 host, ARM64 execution also requires QEMU/binfmt support; Docker
Desktop provides it by default, while Linux hosts need it configured before the
build.

After the build, use the loaded images without rebuilding them:

```shell
# Start the application
DOCKER_DEFAULT_PLATFORM=linux/arm64 \
DOCKER_IMAGE=code-agent:arm64 \
docker compose up --no-build app

# Run tests
DOCKER_DEFAULT_PLATFORM=linux/arm64 \
TEST_DOCKER_IMAGE=code-agent:test-arm64 \
docker compose up --no-build --exit-code-from test test

# Run linters
DOCKER_DEFAULT_PLATFORM=linux/arm64 \
TEST_DOCKER_IMAGE=code-agent:test-arm64 \
docker compose up --no-build --exit-code-from lint lint
```

`--load` is intended for one local platform. To publish a multi-platform image,
use Buildx with `--push`; see [INSTALL.md](INSTALL.md#arm64-and-multi-platform-images).

### Browser sessions

Web login uses a signed, HttpOnly cookie with `SameSite=Lax`. By default,
`WEB_SESSION_HTTPS_ONLY=true` restricts this cookie to HTTPS. When running locally
over HTTP, set `WEB_SESSION_HTTPS_ONLY=false` in `.env` or the process environment
and restart the application; otherwise the browser will return
to the login page after signing in. Keep the default for HTTPS deployments.

The admin application manages its own session. Visiting or logging out of the
admin application preserves the web login, and web logout affects only the web session.

### User feature permissions

Developer rules and the feature-extension checklist are in
[Feature access control](docs/access-control.md).

The admin user creation and editing forms provide independent checkboxes:
Admin Panel, System API, LLM, AI subscriptions, Time Tracking, and Billing. Admin Panel access permits
user and permission management; it does not automatically enable the other features.
AI subscriptions requires LLM access and enables shared Cursor requests.
Billing controls both the balance API and the Selectel balance widget. Time Tracking
controls the tracker, entry/timer operations, and tracking widgets on the Dashboard.
The basic Dashboard remains available to every active web user.

**AI Chat** provides a browser conversation for users with LLM access. Its
history is kept only in the open tab and sent with each request; reloading the
page clears it. For Cursor subscriptions and OpenAI-compatible client-side
function calling, see [Cursor client tools](docs/cursor-client-tools.md).

`is_admin` is preserved as **Superuser (all permissions)**. An active superuser can
access every feature regardless of the checkboxes. Clearing this flag makes the
user's explicit permissions take effect. Inactive users and inactive API tokens
remain blocked, including those belonging to superusers. Authorization changes
apply on the next request through existing sessions and API tokens; login and token
replacement are unnecessary. Authenticated API requests without permission return
`403 Forbidden`; missing or invalid authentication continues to return `401`.

**Upgrade notice:** migration `0006` adds all five permissions as disabled for
existing users without changing `is_admin`, accounts, tokens, or application data.
Existing superusers retain full access. Existing non-superusers lose feature access
until an administrator explicitly grants the required permissions. New users have
superuser access and all feature permissions disabled by default. Review user access
after applying the migration. Rolling back `0006` removes the feature permissions
and restores the previous access rules.

### CLI usages

1. Generate Secrets
   ```bash
   # Generate secure secrets and write them to .env file
   uv run python -m src.cli.generate_secrets
   
   # This will automatically:
   # - Generate random secrets for APP_SECRET_KEY, VENDOR_ENCRYPTION_KEY, DB_PASSWORD, ADMIN_PASSWORD
   # - Append them to .env file with "# Generated secrets" comment
   # - Set file permissions to 600 for security
   ```

2. Simple AI Client
   Configure an API token for a user with LLM and AI subscriptions permissions,
   and choose an exact `cursor:<model-id>` enabled by the administrator.
   The URL below is the Code Agent proxy, not the agents service itself.

   ```bash
   export CLI_AI_VENDOR_URL=http://localhost:8003/api/ai-proxy
   export CLI_AI_API_TOKEN='<your-code-agent-api-token>'
   export CLI_AI_MODEL='cursor:<enabled-model-id>'

   # Interactive conversation with streamed output; exit with /exit or Ctrl-D.
   uv run python -m src.modules.cli.simple_ai_client --interactive --stream

   # One request; CLI arguments override environment variables.
   uv run python -m src.modules.cli.simple_ai_client --vendor-url http://localhost:8003/api/ai-proxy \
     --model 'cursor:<enabled-model-id>' --stream --prompt 'Hello!'

   uv run python -m src.modules.cli.simple_ai_client --help
   ```
   `--token` can override `CLI_AI_API_TOKEN`; the environment variable avoids
   putting the token in shell history. Use `--subscription` to omit sampling
   parameters when a subscription model does not use the `cursor:` prefix.
3. User management (change password)
   ```bash
   # Usage: python -m src.modules.cli.management [OPTIONS]
   # Change the admin password.   
   # Options:
   #   --help                           Show this help message
   #   --username TEXT                  Admin username
   #   --random-password                Generate a random password.
   #   --random-password-length INTEGER Set length of generated random password.

   # Example: change password for admin to auto-generated password with length 32 symbols
   uv run python -m src.modules.cli.management --username admin --random-password --random-password-length 32

   # Example: change password for my-user to password from stdin
   uv run python -m src.modules.cli.management --username my-user
   # ===
   # Changing admin password...
   # Set a new password for my-user
   # New Password: <INPUT>
   # Repeat for confirmation: <INPUT>
   ```

## Swagger Documentation

When enabled, the Swagger documentation is available at `/docs` and ReDoc at `/redoc`.

## Vendor API Key Encryption

The application now supports encrypted storage of vendor API keys using AES-256-GCM encryption. This ensures that sensitive API credentials are not stored in plaintext in the database.

### Encryption Setup

The encryption key is now automatically generated along with other secrets using the `make secrets` command. See the [Environment Setup](#environment-setup) section above for detailed instructions.

The encryption key (`VENDOR_ENCRYPTION_KEY`) is automatically:
- Generated with 32 characters of secure random data
- Written to your `.env` file
- Protected with proper file permissions (600)

API keys will be automatically encrypted when:
   - Creating new vendors through the admin interface
   - Updating existing vendor API keys

## Environment Setup

### Quick Start

1. Copy the environment template:
   ```bash
   cp .env.template .env
   ```

2. Generate secure secrets for your environment:
   ```bash
   make secrets
   ```
   
   This command will automatically:
   - Generate secure random secrets for your application
   - Write them directly to your `.env` file with a "# Generated secrets" comment
   - Set proper file permissions (600) for security
   - Display success messages in the console

   The generated secrets include:
   - `APP_SECRET_KEY` - Secret key for the application
   - `VENDOR_ENCRYPTION_KEY` - Key for encrypting vendor API keys
   - `DB_PASSWORD` - Database password
   - `ADMIN_PASSWORD` - Default admin password

3. Review and update your `.env` file with any additional required settings.

### Environment Variables

| Variable                      | Type   |     Default | Required | Description                                        |
|-------------------------------|--------|------------:|:--------:|----------------------------------------------------|
| API_DOCS_ENABLED              | bool   |       false |          | Enable FastAPI docs (Swagger/ReDoc)                |
| APP_SECRET_KEY                | string |           - |   yes    | Secret key                                         |
| APP_HOST                      | string |   localhost |          | Host address for the application                   |
| APP_PORT                      | int    |        8003 |          | Port for the application                           |
| JWT_ALGORITHM                 | string |       HS256 |          | JWT algorithm                                      |
| HTTP_PROXY_URL                | string |           - |          | Socks5 Proxy URL                                   |
| VENDOR_DEFAULT_TIMEOUT        | int    |          30 |          | Default HTTP timeout for vendor requests (seconds) |
| VENDOR_DEFAULT_RETRIES        | int    |           3 |          | Default HTTP retry attempts for vendor requests    |
| VENDOR_ENCRYPTION_KEY         | string |           - |   yes    | Secret key for vendor API key encryption           |
| SELECTEL_BALANCE_URL          | string |           - |          | Full Selectel Billing API balance endpoint URL     |
| SELECTEL_BALANCE_TOKEN        | string |           - |          | Optional Selectel static token sent in `X-Token`   |
| SELECTEL_BALANCE_CACHE_TTL_SECONDS | int |        3600 |          | Process-local balance cache lifetime in seconds    |
| SELECTEL_BALANCE_USERNAME     | string |           - |          | Service account username for IAM authentication    |
| SELECTEL_BALANCE_ACCOUNT_ID   | string |           - |          | Account ID used to scope the IAM token             |
| SELECTEL_BALANCE_PASSWORD     | string |           - |          | Service account password for IAM authentication    |

Configure either `SELECTEL_BALANCE_TOKEN` or all three service-account variables.
Service-account authentication obtains an account-scoped IAM token and sends it in
`X-Auth-Token`; the application refreshes its cached token before its 24-hour Selectel expiry.
The normalized balance is cached only in the application process for 3600 seconds by default;
set `SELECTEL_BALANCE_CACHE_TTL_SECONDS=0` to disable it.

### Billing balance API

`GET /api/billing/balance/` uses the application's standard API-token authentication and
returns the normalized decimal balance with two fractional digits. `currency` is omitted when
Selectel does not provide it. Selectel's `final_sum` is received in minor currency units and
is divided by 100 before it is returned.

```json
{"balance": "102.12", "currency": "RUB"}
```

### Admin Settings (AdminSettings, env prefix `ADMIN_`)

| Variable                      | Type   |         Default | Required | Description                             |
|-------------------------------|--------|----------------:|:--------:|-----------------------------------------|
| ADMIN_USERNAME                | string |           admin |          | Default admin username                  |
| ADMIN_PASSWORD                | string |     code-admin! |          | Default (initial) admin password        |
| ADMIN_SESSION_EXPIRATION_TIME | int    |          172800 |          | Admin session expiration time (seconds) |
| ADMIN_BASE_URL                | string |           /cadm |          | Admin panel base URL                    |
| ADMIN_TITLE                   | string | CodeAgent Admin |          | Admin panel title                       |

### Logging Settings (LogSettings, env prefix `LOG_`)

| Variable               | Type   |                                                           Default | Required | Description                                      |
|------------------------|--------|------------------------------------------------------------------:|:--------:|--------------------------------------------------|
| LOG_LEVEL              | string |                                                              INFO |          | One of DEBUG / INFO / WARNING / ERROR / CRITICAL |
| LOG_SKIP_STATIC_ACCESS | bool   |                                                             false |          | Skip logging access to static files              |
| LOG_FORMAT             | string | [%(asctime)s] %(levelname)s [%(filename)s:%(lineno)s] %(message)s |          | Log message format                               |
| LOG_DATEFMT            | string |                                                 %d.%m.%Y %H:%M:%S |          | Date format for log timestamps                   |

### Feature Flags (FlagsSettings, env prefix `FLAG_`)

| Variable          | Type | Default | Required | Description         |
|-------------------|------|--------:|:--------:|---------------------|
| FLAG_OFFLINE_MODE | bool |   false |          | Enable offline mode |

### Database (DBSettings, env prefix `DB_`)

| Variable         | Type   |            Default | Required | Description       |
|------------------|--------|-------------------:|:--------:|-------------------|
| DB_DRIVER        | string | postgresql+asyncpg |          | SQLAlchemy driver |
| DB_HOST          | string |          localhost |          | Database host     |
| DB_PORT          | int    |               5432 |          | Database port     |
| DB_USERNAME      | string |           postgres |          | Database username |
| DB_PASSWORD      | string |           postgres |          | Database password |
| DB_DATABASE      | string |         code_agent |          | Database name     |
| DB_POOL_MIN_SIZE | int    |                  - |          | Pool min size     |
| DB_POOL_MAX_SIZE | int    |                  - |          | Pool max size     |
| DB_ECHO          | bool   |              false |          | SQLAlchemy echo   |

### CLI utilities

These are used by `src/cli/simple_ai_client.py`.

| Variable           | Type   | Default | Required | Description                                                             |
|--------------------|--------|--------:|:--------:|-------------------------------------------------------------------------|
| CLI_AI_API_TOKEN   | string |       - |   yes*   | Authorization token for the CLI (required unless `--token` is provided) |
| CLI_AI_TEMPERATURE | float  |     0.7 |          | Sampling temperature                                                    |
| CLI_AI_MAX_TOKENS  | int    |    1000 |          | Max tokens in completion                                                |
| CLI_AI_TIMEOUT     | int    |    3600 |          | HTTP timeout (seconds)                                                  |

### Container / Infra

| Variable     | Type   | Default |       Required       | Description                                                                 |
|--------------|--------|--------:|:--------------------:|-----------------------------------------------------------------------------|
| APP_SERVICE  | string |       - |   yes (container)    | Selects entrypoint behavior: `web` / `test` / `lint`                        | 
| DOCKER_IMAGE | string |       - | yes (docker-compose) | Image tag used by `docker-compose.yml`                                      |
| APP_PORT     | int    |       - | yes (docker-compose) | Port mapping for `docker-compose.yml` (should match application `APP_PORT`) |
