# DooD: workspace bind-mounts miss files in sibling containers — use build context for ephemeral test containers

## Context

- This environment is ai-engkit **Docker-out-of-Docker (DooD)**: `docker` commands inside
  the agent container operate the **host's** Docker daemon.
- A daily release flow needs (part C-d) to run the upstream-changed backend tests in an
  **ephemeral container** against a disposable DB ending in `_test`
  (`backend/tests/conftest.py:_assert_disposable` rejects any other DB name, because
  tests TRUNCATE all tables before each test).

## Problem

- Bind-mounting the workspace into a sibling container does **not** expose this
  container's workspace files:

  ```bash
  docker run --rm -v "$PWD:/repo:ro" --entrypoint ls \
    ghcr.io/tryweb/jt-ipam-backend:latest /repo
  # observed: agent alembic backend deploy scripts   (sparse host-side leftovers)
  # /repo/backend contained "pyproject.toml" as a DIRECTORY, no app/, no alembic.ini
  ```

- The bind source path is resolved on the **host daemon's** filesystem, where
  `/home/devuser/workspace/jt-ipam` is a different/sparse directory — not the
  workspace this container sees.
- First ephemeral-test attempt failed in seconds at the image entrypoint:

  ```
  IsADirectoryError: [Errno 21] Is a directory: 'pyproject.toml'
  ```
- `docker build` is unaffected: the build context is tar-transferred to the daemon,
  so `COPY` sees the real workspace (verified: rebuilt images contained the new
  v1.0.41 code and frontend bundle).

## Solution

Build a throwaway test image from the just-built backend image; never bind-mount
the workspace. Preserve the repo layout because tests resolve paths from
`Path(__file__).parents[2]` (repo root) / `parents[1]` (backend root):

```dockerfile
# .tmp/.../Dockerfile.eph  (build context = repo root; .dockerignore excludes backend/.venv)
FROM ghcr.io/tryweb/jt-ipam-backend:latest
USER root
RUN apt-get update -qq && apt-get install -y -qq git && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "pytest>=8.3" "pytest-asyncio>=0.24" "pytest-timeout>=2.3"
COPY backend/ /repo/backend/
COPY agent/ /repo/agent/
COPY scripts/ /repo/scripts/
COPY frontend/src/i18n/ /repo/frontend/src/i18n/
COPY frontend/package.json /repo/frontend/package.json
WORKDIR /repo/backend
```

Disposable test DB (ephemeral pgvector container on the compose network):

```bash
docker run -d --name jt-ipam-eph-pg --network jt-ipam --network-alias jt-ipam-eph-pg \
  -e POSTGRES_USER=jt_ipam -e POSTGRES_PASSWORD=<random> -e POSTGRES_DB=jt_ipam_test \
  pgvector/pgvector:pg16 postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off
# wait pg_isready, then: CREATE EXTENSION IF NOT EXISTS vector, pg_trgm
```

Runner (no `-v` workspace mount). The backend image entrypoint runs
`alembic upgrade head` against `POSTGRES_DB` first; then execs pytest:

```bash
docker run --rm --name jt-ipam-eph-runner --network jt-ipam --user root -w /repo/backend \
  -e POSTGRES_HOST=jt-ipam-eph-pg -e POSTGRES_DB=jt_ipam_test \
  -e JTIPAM_TEST_DATABASE_URL=postgresql+asyncpg://jt_ipam:<pw>@jt-ipam-eph-pg:5432/jt_ipam_test \
  -e SECRET_KEY=... -e ENCRYPTION_KEY=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA= \
  -e AUDIT_CHAIN_GENESIS=... -e APP_PUBLIC_URL=https://localhost:5173 \
  -e API_PUBLIC_URL=https://localhost:8443 -e APP_ENV=development \
  jt-ipam-eph-tests:local-<date> \
  python -m pytest -q --timeout=300 --durations=25 tests/test_<changed>.py ...
```

Cleanup with a trap (also on failure): `docker rm -f` both ephemeral containers
and `docker rmi` the test image; verify with
`docker ps -a --filter name=jt-ipam-eph` (expect empty).

Details that matter:

- Install `git` in the ephemeral image: the runtime image has no git, and
  `test_powershell_agents.py` shells out to `git ls-files` at collection
  (with git present but no repo, it takes its non-git `rglob` fallback).
- `pwsh` is absent in the slim image, so `NEED_PWSH`-guarded tests skip by design.
- Secrets env must satisfy Settings validation even for `alembic`/collection
  (same dummy values as `.github/workflows/ci.yml` backend job).
- Changed-test list: `git diff --cached --name-only | grep '^backend/tests/test_.*\.py$'`
  captured before the merge commit.

## Why It Works

- Build context transfer bypasses host-path resolution entirely; `COPY` layers
  land inside the image regardless of daemon filesystem layout.
- Reusing the freshly built backend image keeps runtime deps identical to the
  serving stack; only the pytest stack + git are added.
- The `_test` DB name is enforced by `conftest._assert_disposable`
  (suffixes `_test`, `_e2e`), so even a mis-pointed URL fails loudly instead of
  truncating the production `jt_ipam` DB.

## Side Effects / Tradeoffs

- Extra image build layer (apt + pip); acceptable, and the image is deleted after.
- `COPY backend/` duplicates ~70 MB (app + tests) into a throwaway image.
- This workaround is only for **workspace** files. Named volumes and
  `/var/run/docker.sock` mounts used by `docker-compose.yml` are unaffected.
- Do not "fix" this by bind-mounting with a guessed host path; the sparse
  host-side directory still lacks the workspace files.

## Evidence

- 2026-12-30 v1.0.41 release run (steps A–C):
  - Bind-mount attempt: failed immediately with
    `IsADirectoryError: [Errno 21] Is a directory: 'pyproject.toml'`;
    probe `ls /repo` showed only `agent alembic backend deploy scripts`.
  - Build-context attempt: ephemeral PG ready in ~4s; entrypoint migrated the
    test DB to head `0284_device_expiry`; **266 passed, 4 skipped in 101.42s**
    over the 17 upstream-changed backend test files.
  - Cleanup verified: no `jt-ipam-eph*` containers or test image remained.
- Diagnostics:
  - `docker exec jt-ipam-backend-1 sh -c 'which git pwsh'` → git/pwsh absent, bash present.
  - `.dockerignore` excludes `backend/.venv/` (439 MB on host), keeping `COPY backend/` cheap.

## Related Files

- `backend/tests/conftest.py` (`_DISPOSABLE_SUFFIXES`, `_assert_disposable`)
- `backend/Dockerfile` (runtime image has no tests/pytest/git)
- `.github/workflows/ci.yml` (backend job: `jt_ipam_test` service + env pattern)
- `docker-compose.yml` (network name `jt-ipam`)
- `.dockerignore`

## Tags

- dood
- docker
- ephemeral-test-container
- testing
- postgres-test-db
