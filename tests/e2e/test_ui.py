"""What a reader does, in a real browser (Chromium), on desktop and phone widths."""
import json
import re
import os

import pytest

AXE_PATH = os.environ.get("AXE_PATH")


def test_keyboard_opens_story_analyze_and_escape_closes(make_page):
    pg = make_page()
    page = pg.go()
    # The headline is the card's button: reachable and usable from the keyboard
    page.locator("#hero-section .card-open").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector("#articleModal.show")
    page.click("#analyzeBtn")
    page.wait_for_selector(".bait-checks")
    assert page.locator(".an-summary li").count() >= 3
    assert "backs up the headline" in page.locator(".bait-checks").inner_text()
    # The disabled Analyze button dropped focus to <body>; Escape must still close the dialog
    pg.close_dialogs()


def test_numbers_check_flags_conflicting_death_tolls(make_page):
    page = make_page().go()
    chip = page.locator(".chip-figures").first
    assert "Figures conflict" in chip.inner_text()
    chip.click()
    page.wait_for_selector("#coverageSection .numbers-check")
    text = page.locator(".numbers-check").inner_text()
    assert "11" in text and "14" in text and "Reports conflict" in text


def test_blindspots_page_shows_one_sided_story_with_its_lens(make_page):
    page = make_page().go("/?category=blindspots")
    assert "one side" in page.locator("#feedNote").inner_text()
    assert page.locator(".category-link.active").inner_text().strip() == "🔦 Blindspots"
    chip = page.locator(".chip-lens").first
    assert "Only Indian outlets" in chip.inner_text()
    assert page.locator(".news-card").count() == 1          # the two-sided stories are not here
    chip.click()
    page.wait_for_selector("#coverageSection .lens-box")
    text = page.locator(".lens-box").inner_text()
    assert "Only Indian outlets covered this" in text
    assert "Reported first by The Hindu, 1 h before Times of India" in " ".join(text.split())


def test_two_sided_story_says_india_and_abroad(make_page):
    page = make_page().go()
    page.locator(".chip-figures").first.click()             # the Himachal bus story: The Hindu + BBC News
    page.wait_for_selector("#coverageSection .lens-box")
    assert "Covered in India and abroad" in page.locator(".lens-box").inner_text()
    assert page.locator(".chip-lens").count() == 1          # only the Vandalur story, not this one


def test_current_affairs_quiz_end_to_end(make_page):
    page = make_page().go("/current-affairs", wait=".quiz-option")
    total = int(page.locator(".quiz-meta span").first.inner_text().split(" of ")[1])
    assert total >= 3
    page.keyboard.press("1")                                   # answer with the keyboard
    page.wait_for_selector(".quiz-explain")
    assert "From " in page.locator(".quiz-source-line").inner_text()
    assert page.locator(".quiz-option.is-right").count() == 1
    for _ in range(total - 1):
        page.click(".quiz-next")
        page.locator(".quiz-option").first.click()
        page.wait_for_selector(".quiz-explain")
    page.click(".quiz-next")                                    # "See my score"
    page.wait_for_selector(".quiz-end")
    assert page.locator(".quiz-review li").count() == total
    page.reload()                                                # progress and streak survive a reload
    page.wait_for_selector(".quiz-end")
    assert "1-day streak" in page.locator("#caStats").inner_text()


def test_glossary_tab_and_search(make_page):
    page = make_page().go("/current-affairs", wait=".quiz-option")
    page.click("#tabGloss")
    page.fill("#glossSearch", "repo")
    page.wait_for_selector(".gloss-item")
    terms = page.locator(".gloss-item dt").all_inner_texts()
    assert any(t.startswith("Repo rate") for t in terms)
    assert page.locator("#panelQuiz").is_hidden()


def test_glossary_terms_marked_in_story_text(make_page):
    page = make_page().go("/?category=business")
    page.locator(".card-open", has_text="gross NPA").first.click()
    page.wait_for_selector("#modalDescription .gloss, #modalTitle")
    page.wait_for_selector("#articleModal .gloss")
    term = page.locator("#articleModal .gloss").first
    term.click()
    page.wait_for_selector(".gloss-pop")
    marked = page.locator("#articleModal .gloss").all_inner_texts()
    assert {"capital adequacy ratio", "scheduled banks", "Basel III"} <= set(marked)
    assert "capital" in page.locator(".gloss-pop").inner_text().lower()
    page.keyboard.press("Escape")
    assert page.locator(".gloss-pop").count() == 0
    assert page.locator("#articleModal.show").count() == 1      # Escape closed the popover, not the story


def test_share_a_story_and_open_its_page(make_page):
    pg = make_page()
    page = pg.go()
    page.click("#hero-section .card-open")
    page.click("#modalShareBtn")
    page.wait_for_selector("#error-toast.is-info")
    assert "Link copied" in page.locator("#error-message").inner_text()
    link = page.evaluate("navigator.clipboard.readText()")
    assert re.search(r"/story/[0-9a-f]{10}/[a-z0-9-]+$", link), link
    page.goto(link)
    page.wait_for_selector("#storyTitle")
    assert page.locator(".story-reports li").count() >= 2            # the bus story: BBC News + The Hindu
    assert "Deaths" in page.locator("#numTitle ~ table caption").first.inner_text()
    assert page.locator("[data-share]").is_visible()
    img = page.request.get(page.locator('meta[property="og:image"]').get_attribute("content"))
    assert img.status == 200 and img.headers["content-type"] == "image/png"
    page.click("[data-story-analyze]")                                 # the full app still works here
    page.wait_for_selector(".bait-checks")


def test_story_page_reads_without_javascript(make_page):
    pg = make_page()
    page = pg.go()
    href = page.evaluate("(() => { const a = document.querySelector('#hero-section .news-card')._article;"
                         " return `/story/${a.sid}/${a.slug}`; })()")
    nojs = make_page(js=False).page
    nojs.goto(pg.base + href)
    assert nojs.locator("#storyTitle").is_visible()
    assert nojs.locator(".story-reports li").count() >= 2
    assert nojs.locator("[data-share]").is_hidden()                    # nothing that needs JS is offered


def test_question_in_search_box_opens_ask_and_answers(make_page):
    page = make_page().go("/?category=top")
    page.fill("#search-form input", "What is happening with interest rates?")
    page.press("#search-form input", "Enter")
    page.wait_for_selector("#semanticModal.show")
    page.wait_for_selector(".sem-answer, .sem-score", timeout=15000)
    assert "RBI" in page.locator("#semResults").inner_text()


def test_follow_a_story_shows_the_bell(make_page):
    page = make_page().go()
    assert page.locator("[data-follow='open']").is_hidden()
    page.click("#hero-section .card-open")
    page.click("#modalFollowBtn")
    page.wait_for_function("document.querySelector('#modalFollowBtn').textContent.includes('Following')")
    # The bell must show at once, before the server's first check returns (slow networks)
    assert page.locator("[data-follow='open']").is_visible()


def test_offline_analysis_fails_fast_with_a_clear_message(make_page):
    pg = make_page()
    page = pg.go()
    page.click("#hero-section .card-open")
    pg.ctx.set_offline(True)
    page.click("#analyzeBtn")
    page.wait_for_function("document.getElementById('error-message').textContent.includes('offline')", timeout=3000)
    pg.ctx.set_offline(False)


@pytest.mark.parametrize("width", [360, 390, 768, 1024, 1440])
def test_no_horizontal_overflow(make_page, width):
    page = make_page(width=width).go()
    assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth")


def test_phone_navbar_hides_on_scroll_down_and_returns_on_scroll_up(make_page):
    page = make_page(width=390, height=700).go()
    for y in range(100, 1000, 100):
        page.evaluate(f"window.scrollTo(0, {y})")
        page.wait_for_timeout(40)
    page.wait_for_timeout(200)
    assert page.evaluate("document.querySelector('nav.navbar').classList.contains('nav-hidden')")
    page.evaluate("window.scrollTo(0, 850)")
    page.wait_for_timeout(200)
    assert not page.evaluate("document.querySelector('nav.navbar').classList.contains('nav-hidden')")


def _axe(page):
    page.add_script_tag(path=AXE_PATH)
    result = page.evaluate("""async () => {
      const r = await axe.run(document, { resultTypes: ['violations'] });
      return r.violations.filter(v => ['serious', 'critical'].includes(v.impact))
        .map(v => ({ id: v.id, help: v.help, nodes: v.nodes.slice(0, 3).map(n => n.target.join(' ')) }));
    }""")
    return result


@pytest.mark.skipif(not AXE_PATH, reason="set AXE_PATH to run accessibility checks")
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_no_serious_accessibility_violations(make_page, theme):
    pg = make_page(theme=theme, bypass_csp=True)
    page = pg.go()
    problems = _axe(page)
    assert not problems, json.dumps(problems, indent=1)
    page.click("#hero-section .card-open")
    page.click("#analyzeBtn")
    page.wait_for_selector(".bait-checks")
    problems = _axe(page)
    assert not problems, json.dumps(problems, indent=1)
    # Blindspots page with the coverage lens open
    pg.close_dialogs()
    page.goto(pg.base + "/?category=blindspots")
    page.locator(".chip-lens").first.click()
    page.wait_for_selector("#coverageSection .lens-box")
    problems = _axe(page)
    assert not problems, json.dumps(problems, indent=1)
    # Current Affairs: a question with its answer and source shown, then the glossary
    pg.close_dialogs()
    page.goto(pg.base + "/current-affairs")
    page.wait_for_selector(".quiz-option")
    page.locator(".quiz-option").first.click()
    page.wait_for_selector(".quiz-explain")
    problems = _axe(page)
    assert not problems, json.dumps(problems, indent=1)
    page.click("#tabGloss")
    page.wait_for_selector(".gloss-item")
    problems = _axe(page)
    assert not problems, json.dumps(problems, indent=1)
    # A story page
    page.goto(pg.base + "/?category=india")
    page.wait_for_selector(".news-card")
    href = page.evaluate("(() => { const a = document.querySelector('#hero-section .news-card')._article;"
                         " return `/story/${a.sid}/${a.slug}`; })()")
    page.goto(pg.base + href)
    page.wait_for_selector("[data-share]:not([hidden])")
    problems = _axe(page)
    assert not problems, json.dumps(problems, indent=1)
