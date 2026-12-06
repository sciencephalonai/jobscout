"""Tests for ATS URL parsing and HTML embed detection."""

from __future__ import annotations

from jobscout.services.ats_parse import (
    detect_ats_embeds_in_html,
    is_malformed_slug,
    is_valid_slug_chars,
    parse_ats_url,
)


class TestParseAtsUrl:
    def test_greenhouse_boards_and_job_boards(self):
        assert parse_ats_url("https://boards.greenhouse.io/acme/jobs/123") == {
            "ats": "greenhouse", "slug": "acme",
        }
        assert parse_ats_url("https://job-boards.greenhouse.io/acme")["slug"] == "acme"

    def test_greenhouse_eu(self):
        assert parse_ats_url("https://boards.eu.greenhouse.io/acme")["ats"] == "greenhouse"

    def test_lever_and_eu(self):
        assert parse_ats_url("https://jobs.lever.co/acme") == {"ats": "lever", "slug": "acme"}
        assert parse_ats_url("https://jobs.eu.lever.co/acme")["slug"] == "acme"

    def test_workable_smartrecruiters_rippling_recruitee(self):
        assert parse_ats_url("https://apply.workable.com/acme")["ats"] == "workable"
        assert parse_ats_url("https://jobs.smartrecruiters.com/Visa")["ats"] == "smartrecruiters"
        assert parse_ats_url("https://ats.rippling.com/acme/jobs")["slug"] == "acme"
        assert parse_ats_url("https://foo.recruitee.com/o/bar")["slug"] == "foo"

    def test_workday_locale_segment(self):
        parsed = parse_ats_url(
            "https://cornell.wd1.myworkdayjobs.com/en-US/cornellCareerPage/job/123"
        )
        assert parsed == {
            "ats": "workday", "slug": "cornell", "region": "wd1", "site": "cornellCareerPage",
        }

    def test_junk_slug_rejection(self):
        assert is_malformed_slug("..")
        assert is_malformed_slug("...")
        assert is_valid_slug_chars("acme-corp")
        assert not is_valid_slug_chars("..")


class TestDetectEmbeds:
    def test_greenhouse_iframe_embed(self):
        html = (
            '<iframe src="https://boards.greenhouse.io/embed/job_board?for=stripe"></iframe>'
        )
        found = detect_ats_embeds_in_html(html)
        assert any(f["ats"] == "greenhouse" and f["slug"] == "stripe" for f in found)

    def test_lever_link(self):
        html = '<a href="https://jobs.lever.co/notion">Jobs</a>'
        found = detect_ats_embeds_in_html(html)
        assert any(f["ats"] == "lever" and f["slug"] == "notion" for f in found)

    def test_workday_in_page(self):
        html = 'https://acme.wd5.myworkdayjobs.com/en-US/ACME_Careers'
        found = detect_ats_embeds_in_html(html)
        assert any(f["ats"] == "workday" and f["slug"] == "acme" for f in found)