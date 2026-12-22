# Tech Stack

Python 3, standard-library-first. Keep dependencies minimal — this is a university project.

## Stack

- **Language:** Python 3.
- **Queue:** Redis, accessed with the `redis` client. The master pushes jobs with `LPUSH`; workers pop with `BRPOP`. A worker that fails a download re-enqueues the job (or otherwise avoids dropping it) so jobs are not lost on crash.
- **Message format:** JSON (stdlib `json`), with at least `link` and `disk path` fields.
- **HTTP downloads** (workers): `requests`.
- **HTML parsing** (master, Semrush pages): `beautifulsoup4`. Parsing only — no browser automation or JS rendering.
- **CLI:** stdlib `argparse`.
- **Config:** CLI flags, with a few environment variables for connection settings (e.g. `REDIS_HOST`, `REDIS_PORT`). No secrets or hosts hard-coded in source.
- **Logging:** stdlib `logging`, structured and per-process for master and workers.

Dependencies are declared in `requirements.txt`: `redis`, `requests`, `beautifulsoup4`.

## Conventions

- Follow PEP 8; use type hints and docstrings on public functions and classes.
- Master and worker are separate runnable entry points that share `common/` code; they communicate only through the Redis queue.
- Handle failures explicitly: retry transient queue/network errors; skip or re-enqueue malformed messages rather than crashing a worker.

## Common commands

No dependencies are installed yet. Create `requirements.txt` first, then:

```bash
# Set up environment
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Start Redis (local)
redis-server

# Run the master scheduler (crawl, build jobs, enqueue)
python -m master

# Run a worker (start several processes for parallelism)
python -m worker

# Tests (pytest recommended)
pytest
```

Exact module invocation may change once entry points exist — update this section to match.
