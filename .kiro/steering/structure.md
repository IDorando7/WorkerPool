# Project Structure

## Current layout

```
.
├── PROJECT.md          # Phased project plan and scope (source of truth)
└── .kiro/steering/     # Steering docs for the AI assistant
```

No application code exists yet. The layout below is the agreed target.

## Target layout

```
.
├── master/             # Master scheduler: crawl Semrush, extract links, build + enqueue jobs
├── worker/             # Worker: consume jobs, download pages, save to disk
├── common/             # Shared code: Redis queue client, JSON message schema, config, logging
├── tests/              # Tests mirroring the module layout
├── downloads/          # Default on-disk output for downloaded pages (git-ignored)
├── logs/               # Structured log output (git-ignored)
└── requirements.txt    # Dependencies: redis, requests, beautifulsoup4
```

Top-level `master/`, `worker/`, and `common/` are Python packages (each with `__init__.py`).

## Organization rules

- Keep the three concerns separate: **master** (crawl/enqueue), **worker** (consume/download), **common** (Redis client, message format, config, logging shared by both).
- The Redis queue is the only coupling between master and worker; they do not import or call each other.
- Downloaded pages and logs are runtime artifacts — write them under configurable directories and keep those out of version control.
- Test files mirror the source module they cover.

## Where each phase lands

1. **Queue setup, CLI & layout** → `common/` (Redis client, JSON message schema, config, logging) + the package skeleton above.
2. **Master crawler** → `master/` (fetch Semrush country pages, parse HTML, extract top 20 links, build storage paths).
3. **Task enqueueing** → `master/` using `common/` (serialize JSON, push to Redis with retry, log results).
4. **Worker downloads** → `worker/` (consume, download with `requests`, save to the job's disk path).
5. **Parallelism & recovery** → `worker/` + `common/` (multiple worker processes, retries, handling malformed messages / network errors without message loss).
6. **Logging, monitoring & polishing** → `common/` logging plus per-run summaries in master and worker.
