"""In-memory run counters for a single worker run (Phase 6, Requirement 4).

:class:`RunCounters` tallies how a worker disposed of each claimed job during a
run. The three outcome counters (``downloaded``, ``permanently_failed``,
``malformed``) partition the claimed jobs: every claimed job is counted under
exactly one of them via the matching ``record_*`` method. ``recovered`` is an
orthogonal side tally marking jobs that came from startup recovery; it never
changes the partition and satisfies ``recovered <= processed``.

This module is deliberately self-contained: it imports nothing from ``master``
or Redis, so the counting invariant lives in one cheaply testable place.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RunCounters:
    """Mutable in-memory tallies for one worker run.

    :ivar downloaded: claimed jobs saved to disk successfully.
    :ivar permanently_failed: valid jobs that failed every retry attempt.
    :ivar malformed: claimed payloads that failed message validation.
    :ivar recovered: jobs reprocessed from the in-progress list at startup;
        an orthogonal side tally that does not change the outcome partition.
    """

    downloaded: int = 0
    permanently_failed: int = 0
    malformed: int = 0
    recovered: int = 0

    def record_downloaded(self) -> None:
        """Count one claimed job as successfully downloaded."""
        self.downloaded += 1

    def record_permanently_failed(self) -> None:
        """Count one valid job as having failed every retry attempt."""
        self.permanently_failed += 1

    def record_malformed(self) -> None:
        """Count one claimed payload as malformed (failed validation)."""
        self.malformed += 1

    def record_recovered(self) -> None:
        """Mark that the job just counted came from startup recovery.

        Orthogonal to the outcome counters: it is a side tally and does not
        change the ``downloaded``/``permanently_failed``/``malformed`` partition.
        """
        self.recovered += 1

    @property
    def processed(self) -> int:
        """Total claimed jobs: ``downloaded + permanently_failed + malformed``."""
        return self.downloaded + self.permanently_failed + self.malformed

    def summary_fields(self) -> dict[str, int]:
        """Return the four counts for the end-of-run summary log."""
        return {
            "downloaded": self.downloaded,
            "permanently_failed": self.permanently_failed,
            "malformed": self.malformed,
            "recovered": self.recovered,
        }
