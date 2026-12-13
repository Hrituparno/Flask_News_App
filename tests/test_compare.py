"""Coverage intelligence: numbers check and word choice (services/compare.py)."""
import pytest

from services.cluster import cluster, signature
from services.compare import compare, extract_figures, numbers_check, word_choice


def v(source, title, description="", published="2026-12-13T00:00:00Z"):
    return {"source": {"name": source}, "title": title, "description": description, "publishedAt": published}


# ---------------------------------------------------------------- extraction
@pytest.mark.parametrize("text, expected", [
    ("Blast kills 11 and injures more than 1,700", [("deaths", 11, "exact"), ("injured", 1700, "more than")]),
    ("has killed at least 11 people and injured nearly 1,800 others",
     [("deaths", 11, "at least"), ("injured", 1800, "nearly")]),
    ("Eleven dead and 1,770 injured", [("deaths", 11, "exact"), ("injured", 1770, "exact")]),
    ("Death toll rises to 14", [("deaths", 14, "exact")]),
    ("Earthquake of magnitude 7.1 strikes Noto", [("magnitude", 7.1, "exact")]),
    ("A 7.4-magnitude quake", [("magnitude", 7.4, "exact")]),
    ("Two men have died at a festival", [("deaths", 2, "exact")]),
    ("1.2 million people displaced by floods", [("displaced", 1_200_000, "exact")]),
    ("Police arrested 37 people after the protest", [("arrested", 37, "exact")]),
])
def test_extracts_figures(text, expected):
    got = [(m, v, q) for m, v, q, _ in extract_figures(text)]
    assert got == [(m, pytest.approx(v), q) for m, v, q in expected]


@pytest.mark.parametrize("text", [
    "The 2001 attack on Parliament is remembered",       # a year, not a count
    "A 16-year-old was arrested",                        # an age
    "Diesel prices rose 5 per cent",                     # "die" must not match "diesel"
    "India, Canada sign $48-billion trade pact",         # money is out of scope
    "Tariffs cut on 95% of trade",                       # percentages too
    "Inflation hit 6.3% in November",
    "Magnitude of the problem: 400 pages",               # magnitude only for 2-10
    "Rescuers recovered three more bodies from the gorge",   # "rescuers" is a noun, not a rescue count
])
def test_ignores_non_counts(text):
    assert extract_figures(text) == []


# ----------------------------------------------------------- numbers check
def test_serbia_blast_figures_vary_but_do_not_conflict():
    # Real reports of the 12 Dec 2026 Serbian factory blast.
    versions = [
        v("The Guardian", "Huge blast at Serbian explosives factory kills at least 11 people",
          "has killed at least 11 people and injured more than 1,700", "2026-12-13T01:18:17Z"),
        v("BBC News", "Blast at Serbia explosives factory kills 11 and injures more than 1,700", "",
          "2026-12-13T02:09:38Z"),
        v("DW", "Blast at Serbian explosives factory kills 11, injures over 1,700", "", "2026-12-12T12:41:00Z"),
        v("Al Jazeera", "Eleven dead and 1,770 injured after blasts", "", "2026-12-12T18:00:00Z"),
        v("NPR", "Explosion injures at least 1,300", "", "2026-12-12T08:00:00Z"),
    ]
    result = numbers_check(versions)
    by_metric = {m["metric"]: m for m in result["metrics"]}
    assert by_metric["deaths"]["status"] == "agree"
    injured = by_metric["injured"]
    assert injured["status"] == "varies"          # 1,300 vs 1,770: consistent, but the count changed
    assert result["status"] == "varies"
    assert injured["reports"][0]["source"] == "BBC News"          # newest report first
    assert {r["figure"] for r in injured["reports"]} >= {"more than 1,700", "1,770", "at least 1,300"}


def test_exact_counts_that_differ_conflict():
    result = numbers_check([v("A", "Bus crash kills 11"), v("B", "14 dead in bus crash")])
    assert result["status"] == "conflict"
    assert result["metrics"][0]["label"] == "Deaths"


def test_magnitude_difference():
    result = numbers_check([v("A", "Magnitude 7.1 quake hits Noto"), v("B", "7.4-magnitude earthquake in Noto")])
    assert result["metrics"][0]["status"] == "conflict"


def test_one_outlet_only_is_not_a_comparison():
    assert numbers_check([v("A", "Bus crash kills 11"), v("B", "Bus crash in hills")]) is None


def test_rising_toll_within_one_report_uses_latest():
    result = numbers_check([v("A", "Toll rises from 11 to 14"), v("B", "14 killed in blast")])
    assert result["metrics"][0]["status"] == "agree"


# -------------------------------------------------------------- word choice
def test_word_choice_shows_different_vocabulary():
    found = word_choice([
        v("BBC News", "Militants attack army post"),
        v("Al Jazeera", "Fighters attack army post"),
        v("DW", "Gunmen attack army post"),
    ])
    groups = {g["label"]: g for g in found}
    armed = groups["Describing armed groups"]
    assert {c["source"]: c["words"] for c in armed["choices"]} == {
        "BBC News": ["militants"], "Al Jazeera": ["fighters"], "DW": ["gunmen"]}
    assert "Describing the attack" not in groups       # everyone said "attack": nothing to show


def test_neutral_style_differences_are_not_framing():
    assert word_choice([v("A", "11 killed in blast"), v("B", "11 dead in blast")]) == []
    found = word_choice([v("A", "11 killed in village"), v("B", "Village massacre leaves 11 dead")])
    assert found and found[0]["label"] == "Describing deaths"


def test_compare_none_for_single_outlet_or_nothing_found():
    assert compare([v("A", "Bus crash kills 11")]) is None
    assert compare([v("A", "Markets rally"), v("B", "Stocks climb")]) is None


# ---------------------------------------------------------- in the clusters
def _item(src, title, desc="", ts=100):
    return {"source": {"name": src}, "title": title, "description": desc, "url": f"https://{src}.x/{ts}",
            "urlToImage": None, "_ts": ts, "_sig": signature(title, desc), "publishedAt": None}


def test_cluster_carries_compare():
    cards = cluster([
        _item("bbc", "Bus crash in Himachal kills 11 pilgrims", "The bus fell into a gorge near Shimla.", 200),
        _item("hindu", "Himachal bus crash: 14 pilgrims killed near Shimla", "The bus fell into a gorge.", 100),
    ])
    assert len(cards) == 1
    assert cards[0]["compare"]["numbers"]["status"] == "conflict"


def test_single_source_card_has_no_compare():
    [card] = cluster([_item("bbc", "Bus crash in Himachal kills 11 pilgrims")])
    assert "compare" not in card


def test_comma_after_a_number_is_a_clause_break_not_a_digit_group():
    from services.compare import extract_figures
    figs = [(m, v) for m, v, *_ in extract_figures("Serbia factory blast kills 11, injures 25")]
    assert figs == [("deaths", 11.0), ("injured", 25.0)]
    assert [v for _, v, *_ in extract_figures("Floods: 1,00,000 evacuated, 1,250 rescued")] == [100000.0, 1250.0]
