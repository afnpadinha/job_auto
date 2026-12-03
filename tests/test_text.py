from job_scout.text import html_to_text


def test_paragraphs_are_separated_by_a_blank_line() -> None:
    assert html_to_text("<p>First paragraph.</p><p>Second paragraph.</p>") == (
        "First paragraph.\n\nSecond paragraph."
    )


def test_headings_start_their_own_paragraph() -> None:
    assert html_to_text("<h2>Your tasks</h2>\n<p>Build things.</p>") == (
        "Your tasks\n\nBuild things."
    )


def test_list_items_become_dash_lines() -> None:
    assert html_to_text("<ul><li>Python</li><li>SQL</li></ul>") == "- Python\n- SQL"


def test_a_line_break_tag_starts_a_new_line() -> None:
    assert html_to_text("Line one<br>Line two<br/>Line three") == "Line one\nLine two\nLine three"


def test_entities_are_decoded() -> None:
    assert html_to_text("<p>Tom &amp; Jerry &lt;3 caf&eacute;</p>") == "Tom & Jerry <3 café"


def test_extra_spaces_and_newlines_are_collapsed() -> None:
    assert html_to_text("<p>Build   things\n\n\n\n   fast</p>") == "Build things\n\nfast"


def test_scripts_and_styles_are_dropped() -> None:
    assert html_to_text("<style>p {color: red}</style><p>Hello</p><script>alert(1)</script>") == (
        "Hello"
    )


def test_html_escaped_twice_is_still_cleaned() -> None:
    assert html_to_text("&lt;h3 class=&quot;x&quot;&gt;About the role&lt;/h3&gt; Fast") == (
        "About the role\n\nFast"
    )


def test_a_less_than_sign_that_is_not_a_tag_is_kept() -> None:
    assert html_to_text("Salary < 50k and experience > 3 years") == (
        "Salary < 50k and experience > 3 years"
    )


def test_a_tag_cut_off_at_the_end_is_dropped() -> None:
    assert html_to_text("<p>Hello</p><p>Wor</") == "Hello\n\nWor"
    assert html_to_text("<p>Hello <str") == "Hello"
    assert html_to_text("<p>Hello</p><") == "Hello"


def test_punctuation_is_kept() -> None:
    text = "<p>Python, SQL & Docker (3+ years); e-mail: jobs@x.com - apply now!</p>"
    assert html_to_text(text) == "Python, SQL & Docker (3+ years); e-mail: jobs@x.com - apply now!"


def test_plain_text_passes_through() -> None:
    assert html_to_text("Just some text.") == "Just some text."


def test_empty_markup_gives_empty_text() -> None:
    assert html_to_text("") == ""
    assert html_to_text("<p> </p>") == ""
