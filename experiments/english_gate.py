"""The pipeline's language gate, for the experiments' rows: keep only English postings.

Uses the same detector and the same minimum as `job_scout.pipeline.language`, on the title and
the description (HTML made plain first), so the experiments drop the postings the pipeline would
drop. Like the pipeline, it leans towards keeping: a text whose language cannot be told is kept.
Needs `src/` in the image (`--build` after a change there).
"""

from job_scout.pipeline.language import ENGLISH_SHARE_MINIMUM, english_share
from job_scout.text import html_to_text


def is_english_posting(title: object, description: object) -> bool:
    """True if the posting is English, or its language is unclear.

    Anything that is not text counts as empty.
    """
    text = html_to_text(description) if isinstance(description, str) else ""
    heading = title if isinstance(title, str) else ""
    share = english_share(f"{heading}. {text}")
    return share is None or share >= ENGLISH_SHARE_MINIMUM
