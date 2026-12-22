"""Rules every page keeps for keyboard and screen reader use (minuit-88o).

These hold the markup to what the check of 2026-12-22 fixed. Contrast, zoom and real
keyboard use need a browser: docs/contributing.md says how to check them.
"""

import re
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from itertools import pairwise

import pytest
from test_pages import ROLES, client  # noqa: F401  (client is a fixture)

from minuit.events import Event

VOID = {"area", "base", "br", "col", "hr", "img", "input", "link", "meta", "source", "wbr"}
PAGES = ["/", "/feed", "/people", "/people/agent-1", "/search", "/search?q=a", "/settings", "/tour", "/p/syn",
         "/p/syn/board", "/p/syn/insights", f"/p/syn/issues/{ROLES['A2']}", f"/p/syn/explore/{ROLES['A2']}"]


class Page(HTMLParser):
    """Every element with its attributes and the elements around it."""

    def __init__(self, html: str):
        super().__init__()
        self.open: list[tuple[str, dict]] = []
        self.found: list[tuple[str, dict, list[tuple[str, dict]]]] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.found.append((tag, dict(attrs), list(self.open)))
        if tag not in VOID:
            self.open.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        for i in range(len(self.open) - 1, -1, -1):
            if self.open[i][0] == tag:
                del self.open[i:]
                break


@pytest.fixture
def pages(client):  # noqa: F811
    now = datetime.now(UTC)
    client.app.state.store.add_events("syn", [
        Event((now - timedelta(minutes=n)).isoformat(), "closed", ROLES["A2"], "status", "open", "closed",
              actor=actor, reason="Done", source="interactions", source_id=f"now-{n}")
        for n, actor in enumerate(["agent-1", "general-purpose-ab12cd", "general-purpose-ef34ab"])])

    def get(url: str) -> Page:
        response = client.get(url)
        assert response.status_code == 200, url
        return Page(response.text)
    return get


@pytest.mark.parametrize("url", PAGES)
def test_a_page_can_be_used_without_a_mouse_or_a_screen(pages, url):
    found = pages(url).found
    links = [a for tag, a, _ in found if tag == "a"]
    assert links[0]["href"] == "#main"  # the skip link comes first
    assert [a["id"] for tag, a, _ in found if tag == "main"] == ["main"]

    # Several groups of links on a page are told apart by name.
    names = [a.get("aria-label") for tag, a, _ in found if tag == "nav"]
    assert None not in names and len(set(names)) == len(names)

    levels = [int(tag[1]) for tag, _, _ in found if re.fullmatch("h[1-6]", tag)]
    assert all(b <= a + 1 for a, b in pairwise(levels)), levels

    for tag, attrs, around in found:
        inside = [t for t, _ in around]
        # A control inside a control can't be reached or named reliably.
        assert not (tag in {"a", "button"} and {"a", "button", "summary"} & set(inside)), attrs
        if any(a.get("id") == "live" for _, a in around):
            # Put back on every update, so it would be read out again each time: live.js announces.
            assert attrs.get("role") not in {"alert", "status"} and "aria-live" not in attrs, attrs
        if tag == "li":
            assert "tabindex" not in attrs and "aria-expanded" not in attrs


def test_the_menu_says_which_page_is_open(pages):
    for url, name in (("/", "/"), ("/feed", "/feed"), ("/people", "/people")):
        current = [a["href"] for tag, a, _ in pages(url).found if tag == "a" and a.get("aria-current") == "page"]
        assert [re.sub(r"^https?://[^/]+", "", href) for href in current] == [name]
    assert not [a for _, a, _ in pages("/p/syn").found if a.get("aria-current") == "page"]


def test_each_change_block_has_a_button_that_says_whether_it_is_open(pages):
    found = pages("/feed").found
    blocks = [a for tag, a, _ in found if "ev-group" in (a.get("class") or "")]
    buttons = [a for tag, a, _ in found if tag == "button" and a.get("class") == "ev-more"]
    assert blocks and len(buttons) == len(blocks)
    assert all(b["aria-expanded"] == "false" and "hidden" in b for b in buttons)  # live.js shows it if needed


def test_a_group_of_subagents_still_links_to_their_changes(pages):
    around = [around for tag, a, around in pages("/people").found if tag == "a" and "general-purpose" in a["href"]]
    assert around and all("summary" not in [t for t, _ in a] for a in around)


def test_one_long_word_from_an_agent_cannot_widen_a_page(pages):
    body = next(a for tag, a, _ in pages("/people").found if tag == "body")
    assert "break-words" in body["class"].split()


def test_a_search_says_how_many_it_found(pages):
    summary = [a["data-summary"] for _, a, _ in pages("/search?q=a").found if "data-summary" in a]
    assert len(summary) == 1 and re.fullmatch(r"\d+ match(es)?", summary[0])
