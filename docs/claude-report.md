# Claude's review of Codex's RSS parser

Scope: `src/job_scout/sources/rss.py`, `tests/sources/test_rss.py` and `tests/fixtures/funding_feed.xml`, as they were on 2026-12-16 while Codex still held the claim. Written at Afonso's request ("test and break what Codex did").

The parser is sound for normal feeds, and its own tests pass. I found **one real crash on hostile input** and **seven places where the tests would not notice a bug**. Nothing in Codex's files was changed: every attack ran on a copy in a scratch folder, or called `parse_rss` read-only.

## What was already good

- Codex's 14 tests pass, ruff and format are clean.
- 30,000 items parse in 0.4 seconds.
- A bad item is reported on its own and the rest of the feed is kept.
- Feeds that are not RSS, are empty, have an unknown encoding or contain a document type declaration (the entity-expansion attack) all end in a clean `FetchError("bad_response")`.
- A GUID with surrounding spaces and the same GUID without them count as one article.
- The first item with a given GUID wins, and an unreadable first item does not hide a readable second one.
- Dates in many forms (`GMT`, `+0100`, year 9999 with an extreme offset) never raise.

## Findings in the parser

| Priority | Finding | How to reproduce | Suggested fix |
| --- | --- | --- | --- |
| Medium | **A deeply nested item crashes the parser with `RecursionError`**, which is not a `FetchError`, so the whole feed is lost and the run is recorded as `other` | `parse_rss(b"<rss><channel><item><title>T</title><link>https://f.example/a</link>" + b"<a>"*20000 + b"</a>"*20000 + b"</item></channel></rss>")`. The failing call is `ET.tostring(item)` at `rss.py:61`, which sits outside the `try` | Refuse documents deeper than a small limit (count depth in `_FeedTreeBuilder.start` and `end`, raise `FetchError("bad_response", ...)`), or catch `RecursionError` per item and report it as a failure. Test with the line above |
| Low | A feed that declares a default XML namespace on `<rss>` is rejected with "RSS feed has no channel", which is the wrong reason | `parse_rss(b"<rss version='2.0' xmlns='http://example.com/ns'><channel>...</channel></rss>")` | Either accept `{ns}rss` and `{ns}channel` or say "unexpected namespace" in the error. Rare for RSS 2.0, so this is only about a misleading message |
| Low | Any document type declaration is refused, including the harmless Netscape RSS 0.91 one that some old feeds still carry | Feed starting with `<!DOCTYPE rss PUBLIC "-//Netscape Communications//DTD RSS 0.91//EN" "...">` | A judgement call, not a bug: refusing is the safe choice and the comment says why. Keep it, but note it in the docs so a feed that fails for this reason is understood. Decide again if a real source needs it |
| Low | One invalid XML character (for example byte `0x01`) anywhere in the feed rejects the whole feed | `<title>Bad \x01 char</title>` next to a good item | Correct under XML 1.0 and the error is visible. If a real feed does this, strip control characters from the bytes before parsing |
| Low | `pubDate` with the zone `-0000` gives no date, although RFC 2822 means "UTC, zone unknown" | `Tue, 01 Dec 2026 10:30:00 -0000` gives `published_at = None` | Treat a naive result as UTC, or leave it and accept that some feeds lose their date |
| Low | `isPermaLink="True"` (capital T) is treated as "not a link", so a GUID-only item is reported as having no URL | `<guid isPermaLink='True'>https://f.example/g</guid>` and no `<link>` | Compare with `.lower()` |
| Note | `http://169.254.169.254/latest/meta-data` and other internal addresses are accepted as article URLs | Item with that `<link>` gives one article | Fine for a parser that does not fetch. **The step that later fetches article pages must refuse private and link-local addresses** (server-side request forgery). Not a bug today; written down so it is not forgotten |

## Gaps in the tests

I broke a copy of `rss.py` in 19 ways. **12 were caught and 7 survived**: the tests would pass with each of these bugs in the code.

| Surviving bug | Why the tests miss it | Suggested test |
| --- | --- | --- |
| Any URL scheme is accepted (`ftp://`, `file://host/...`) | The only scheme test is `javascript:alert(1)`, and that is also rejected for having no host, so the scheme check itself is never exercised | Parametrise the invalid-link test with `ftp://f.example/a` and `file://host/x` |
| Spaces inside a URL are accepted | No test has a URL with a space | Add `https://f.example/a b` |
| Feed order is lost (articles sorted instead of kept in feed order) | The expected id list in the first test is already in alphabetical order, so a sorted result looks right | Put a feed whose first item sorts last, for example `zzz` first, and assert the order |
| A naive `pubDate` (no zone) is treated as UTC | Only the unparseable date `unknown` is tested | Test `-0000` or a date with no zone and say which result is intended |
| A date is not converted to UTC | `datetime(2026,12,1,9,30,tzinfo=UTC)` equals the same moment in `+01:00`, so the comparison cannot tell | Also assert `published_at.utcoffset() == timedelta(0)` |
| The root element name is not checked | No test has a non-`rss` root that contains a `<channel>` | Add `<foo><channel/></foo>` to the invalid feeds |
| Spaces around a GUID or link are not stripped | The fixture has none | Add `<guid> funding-101 </guid>` and `<link> https://... </link>` to a test |

## Verification

- **Ran:** `pytest tests/sources/test_rss.py` (14 passed); `ruff check` and `ruff format --check` on both files; 19 deliberate bugs on a scratch copy of `rss.py` with a scratch copy of the tests; 18 hostile or awkward feeds through `parse_rss`.
- **Not checked:** a real feed from EU-Startups or brutkasten (the URLs are still unconfirmed), saving articles to the database, wiring into the worker, and how `html_to_text` handles hostile HTML. Memory use on a very large feed was not measured, only speed.

— Claude
