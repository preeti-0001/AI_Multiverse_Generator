from mvgen.media.ffmpeg import build_srt, clean_line, srt_time


def test_clean_line_strips_directions_and_quotes():
    assert clean_line('(whispers) "Hello?"  [beat] *sighs* Is anyone   here?') == "Hello? Is anyone here?"
    assert clean_line('"Run."') == "Run."
    assert clean_line("(laughs)") == ""


def test_srt_is_sorted_non_overlapping_and_wrapped():
    srt = build_srt([(5.0, 6.0, "Second"), (0.5, 9.0, "First line that is quite long and needs to wrap onto two lines "
                                                     "because it is long"), (7.0, 7.1, "Short"), (8.0, 9.0, "  ")])
    blocks = srt.strip().split("\n\n")
    assert len(blocks) == 3
    first = blocks[0].splitlines()
    assert first[0] == "1"
    assert first[1] == f"{srt_time(0.5)} --> {srt_time(4.95)}"
    assert 2 <= len(first[2:]) <= 2 and all(len(x) <= 60 for x in first[2:])
    assert blocks[2].splitlines()[1] == f"{srt_time(7.0)} --> {srt_time(7.8)}"  # minimum length


def test_srt_time_format():
    assert srt_time(3723.456) == "01:02:03,456"
