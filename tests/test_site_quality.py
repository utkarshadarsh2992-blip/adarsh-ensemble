"""Deterministic, non-runtime Website Studio source quality checks."""
from site_quality import audit_site


def codes(report):
    return {issue["code"] for issue in report["issues"]}


def test_nested_local_html_css_and_fragment_references_resolve_with_query_decode():
    files = {
        "index.html": (
            '<html lang="en"><head><title>Home</title><meta name="viewport" content="width=device-width">'
            '<style>.hero{background:url("assets/hero.svg?v=2")}</style></head><body>'
            '<a href="pages/about.html?from=home#team%2Dlist">About</a>'
            '<img src="assets/hero.svg?cache=1" srcset="assets/hero.svg 1x, data:image/svg+xml,%3Csvg%3E 2x">'
            '<button title="Menu">Menu</button></body></html>'
        ),
        "pages/about.html": '<html lang="en"><head><title>About</title></head><body><h2 id="team-list">Team</h2></body></html>',
        "assets/hero.svg": '<svg xmlns="http://www.w3.org/2000/svg"></svg>',
    }
    report = audit_site(files)
    assert report["blocking"] == 0
    assert "missing_local_reference" not in codes(report)
    assert "missing_fragment" not in codes(report)


def test_css_import_inline_style_and_srcset_missing_assets_are_blocking():
    files = {
        "index.html": '<!doctype html><style>.hero{background:url(assets/missing.svg)}</style><img srcset="images/missing.webp 2x">',
        "css/site.css": '@import "theme/missing.css"; .x{background:url("fonts/missing.woff2")} ',
    }
    report = audit_site(files)
    assert report["blocking"] >= 3
    assert {"missing_local_reference"} <= codes(report)
    assert {issue["path"] for issue in report["issues"] if issue["severity"] == "blocking"} == {"index.html", "css/site.css"}


def test_external_and_mail_links_are_ignored_but_traversal_is_blocking():
    files = {
        "index.html": (
            '<a href="https://example.test/remote">external</a><a href="mailto:a@example.test">mail</a>'
            '<a href="tel:+123">call</a><a href="%2E%2E/secret.html">bad</a>'
        )
    }
    report = audit_site(files)
    assert "missing_local_reference" not in codes(report)
    assert "unsafe_local_reference" in codes(report)
    assert report["blocking"] == 1


def test_fragment_ids_are_literal_while_url_fragment_is_decoded():
    files = {
        "index.html": '<a href="#a%20b">right</a><a href="#a%2Fb">wrong</a><div id="a b"></div>',
    }
    report = audit_site(files)
    assert sum(issue["code"] == "missing_fragment" for issue in report["issues"]) == 1


def test_sparse_valid_html_only_warns_and_semantic_controls_do_not_false_positive():
    files = {
        "index.html": (
            '<html lang="en"><head><title>Small</title><meta name="viewport" content="width=device-width"></head>'
            '<body><label for="email">Email</label><input id="email">'
            '<button>Send</button><button aria-label="Close"></button></body></html>'
        )
    }
    report = audit_site(files)
    assert report["blocking"] == 0
    assert "missing_label" not in codes(report)
    assert report["warnings"] == 0


def test_malformed_external_url_never_crashes_and_is_only_a_warning():
    report = audit_site({"index.html": '<html><head><title>x</title></head><body><img src="http://["></body></html>'})
    assert "malformed_reference" in codes(report)
    assert report["blocking"] == 0


def test_report_is_bounded_and_declares_source_scope():
    html = "<a href='missing-%d.html'>x</a>" * 100
    report = audit_site({"index.html": html})
    assert report["scope"] == "source"
    assert len(report["issues"]) <= 48
    assert all(set(issue) == {"code", "path", "message", "severity"} for issue in report["issues"])
