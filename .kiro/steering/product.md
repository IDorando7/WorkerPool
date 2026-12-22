# Product

WorkerPool is a university Python project: a small distributed web-page downloader built around a shared Redis queue.

- A **master scheduler** crawls Semrush country listing pages (HTML parsing only), extracts the top 20 site links per country, generates a disk storage path for each, and enqueues one download job per link.
- Multiple **workers** run in parallel, pull jobs from the queue, download the page HTML, and save it to the path given in the job.

Jobs are JSON messages carrying at least the target `link` and the destination `disk path`.

## Goals

- Parallel downloading across several worker instances.
- Reliability: retry failed enqueues and downloads, tolerate malformed messages and network errors, avoid message loss.
- Observability: structured logs from master and workers, plus a per-run summary of processed tasks.

## Scope rules

- This is coursework, not an enterprise application. Keep it simple, modular, and easy to explain in a defense.
- Avoid unnecessary abstractions and dependencies.
- Do not add features outside the assignment.
- `PROJECT.md` is the source of truth for scope. Preserve its six development phases and their order:
  1. Queue setup, CLI parsing & system layout
  2. Master crawler for Semrush country pages
  3. Task enqueueing by master
  4. Worker implementation for page downloads
  5. Parallelism, scaling & failure recovery
  6. Logging, monitoring & system polishing

## Status

Greenfield — no application code yet.
