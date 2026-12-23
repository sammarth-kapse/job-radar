from __future__ import annotations

from job_radar.text import html_to_text, tidy


def test_an_image_pasted_into_the_text_is_left_out() -> None:
    assert (
        tidy("[data:image/png;base64,iVBORw0KGgo+/A==]\n\nWe build robots.") == "We build robots."
    )
    assert html_to_text("<p>Robots</p>(data:image/jpeg;base64,/9j/4A)") == "Robots\n()"


def test_a_bullet_keeps_the_paragraph_inside_it() -> None:
    assert html_to_text("<ul><li><p>Write Go</p></li></ul>") == "- Write Go"
