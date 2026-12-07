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

    def test_workday_en_us_case_insensitive_locale(self):
        parsed = parse_ats_url("https://acme.wd5.myworkdayjobs.com/en-us/ACME_Careers")
        assert parsed["site"] == "ACME_Careers"
        assert parsed["region"] == "wd5"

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
        html = (
            "<html><body><nav>Careers</nav><p>Apply via our board:</p>"
            '<a href="https://acme.wd5.myworkdayjobs.com/en-US/ACME_Careers">'
            "Open roles</a><footer>Acme Inc</footer></body></html>"
        )
        found = detect_ats_embeds_in_html(html)
        assert any(
            f["ats"] == "workday" and f["slug"] == "acme" and f.get("site") == "ACME_Careers"
            for f in found
        )

    def test_greenhouse_docs_link_ignored(self):
        html = '<a href="https://support.greenhouse.io/hc/en-us/articles/foo">Help</a>'
        assert detect_ats_embeds_in_html(html) == []

    def test_lever_substring_not_matched(self):
        html = "<p>We leverage.co-style growth strategies only.</p>"
        assert not any(f["ats"] == "lever" for f in detect_ats_embeds_in_html(html))

    def test_uppercase_host_url(self):
        parsed = parse_ats_url("HTTPS://BOARDS.GREENHOUSE.IO/AcmeCorp/jobs")
        assert parsed and parsed["slug"] == "AcmeCorp"