"""Tests for deterministic disk-path generation (master/paths.py).

Covers the exact example path, determinism across repeated calls, the rank
prefix form, and host normalization (scheme and leading ``www.`` stripping).

Validates: Requirements 9.3, 5.1, 5.2, 5.3
"""

from master.paths import disk_path_for, host_of


def test_disk_path_for_matches_exact_example():
    assert (
        disk_path_for("downloads", "ro", 1, "https://google.com")
        == "downloads/ro/01_google.com.html"
    )


def test_disk_path_for_is_deterministic_across_repeated_calls():
    args = ("downloads", "ro", 1, "https://google.com")
    first = disk_path_for(*args)
    second = disk_path_for(*args)
    assert first == second


def test_disk_path_for_uses_two_digit_rank_prefix():
    assert disk_path_for("downloads", "ro", 1, "https://google.com").startswith(
        "downloads/ro/01_"
    )
    assert disk_path_for("downloads", "ro", 12, "https://google.com").startswith(
        "downloads/ro/12_"
    )


def test_host_of_strips_scheme_and_leading_www_and_lowercases():
    assert host_of("https://www.Example.COM/path") == "example.com"


def test_host_of_keeps_host_without_www():
    assert host_of("https://google.com") == "google.com"


def test_disk_path_for_starts_with_out_base_and_country_segment():
    cases = [
        ("downloads", "ro", 1, "https://google.com"),
        ("downloads", "us", 5, "https://www.example.com/path"),
        ("out", "de", 20, "https://sub.domain.co/x"),
        ("data/pages", "fr", 3, "https://www.site.org"),
    ]
    for out_base, country, position, url in cases:
        path = disk_path_for(out_base, country, position, url)
        assert path.startswith(f"{out_base}/{country}/")
