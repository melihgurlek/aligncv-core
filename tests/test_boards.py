"""Board adapters on canned answers in each system's real shape: no network."""
import pytest

from aligncv import boards as B


def canned(monkeypatch, answers: dict):
    """Serve get_json from a dict of URL prefix -> payload, and record what was asked for."""
    asked = []

    def fake(url):
        asked.append(url)
        for prefix, payload in answers.items():
            if url.startswith(prefix):
                if isinstance(payload, Exception):
                    raise payload
                return payload
        raise B.BoardError("the board answered 404")

    monkeypatch.setattr(B, "get_json", fake)
    return asked


def test_html_to_text_keeps_paragraphs_and_lists_and_drops_markup():
    html = ("<h3>About</h3><p>We make <b>games</b>&nbsp;people&nbsp;play.</p>"
            "<ul><li><p>Ship features</p></li><li><p>Review code</p></li><li></li></ul><p>Thanks</p>")
    assert B.html_to_text(html) == "About\n\nWe make games people play.\n- Ship features\n- Review code\n\nThanks"


def test_fold_reads_turkish_capitals_as_their_plain_letters():
    assert B.fold("İSTANBUL") == B.fold("Istanbul") == "istanbul"
    assert B.fold("Türkiye") == "turkiye" and B.fold("Sarıyer") == "sariyer"


def test_greenhouse_unescapes_its_escaped_content(monkeypatch):
    canned(monkeypatch, {"https://boards-api.greenhouse.io/v1/boards/goodjobgames/jobs": {"jobs": [{
        "id": 4968083003, "title": " Game Developer ", "location": {"name": "Sarıyer, Istanbul"},
        "absolute_url": "https://job-boards.greenhouse.io/goodjobgames/jobs/4968083003",
        "first_published": "2022-02-11T12:55:28-05:00", "company_name": "Good Job Games",
        "content": "&lt;p&gt;Unity &amp;amp; C#&lt;/p&gt;"}]}})
    [p] = B.fetch("greenhouse", "goodjobgames")
    assert p["id"] == "4968083003" and p["title"] == "Game Developer"
    assert p["text"] == "Unity & C#" and p["posted"] == "2022-02-11"
    assert p["employer"] == "Good Job Games" and (p["ats"], p["board"]) == ("greenhouse", "goodjobgames")


def test_lever_joins_the_description_its_lists_and_the_closing_text(monkeypatch):
    canned(monkeypatch, {"https://api.lever.co/v0/postings/cometgames": [{
        "id": "abc", "text": "Software Engineer (New Grad)", "workplaceType": "onsite",
        "categories": {"location": "Istanbul", "allLocations": ["Istanbul"]},
        "hostedUrl": "https://jobs.lever.co/cometgames/abc", "createdAt": 1766401978539,
        "descriptionPlain": "We are looking for a new grad.",
        "lists": [{"text": "Requirements", "content": "<li>Knowledge of OOP</li><li>Interest in Unity</li>"}],
        "additionalPlain": "Monthly net salary is 300.000 TL"}]})
    [p] = B.fetch("lever", "cometgames")
    assert p["text"] == ("We are looking for a new grad.\n\nRequirements\n- Knowledge of OOP\n"
                         "- Interest in Unity\n\nMonthly net salary is 300.000 TL")
    assert p["location"] == "Istanbul" and p["remote"] is False and p["posted"] == "2025-12-22"


def test_ashby_trusts_the_workplace_type_over_the_remote_flag(monkeypatch):
    job = {"id": "x", "title": "PR Specialist", "location": "Barcelona", "secondaryLocations": [],
           "isRemote": True, "workplaceType": "Hybrid", "isListed": True,
           "jobUrl": "https://jobs.ashbyhq.com/codeway/x", "descriptionPlain": "About us",
           "publishedAt": "2026-10-01T15:39:15.520+00:00"}
    hidden = {**job, "id": "y", "isListed": False}
    remote = {**job, "id": "z", "workplaceType": "Remote", "secondaryLocations": [{"location": "Istanbul"}]}
    canned(monkeypatch, {"https://api.ashbyhq.com/posting-api/job-board/codeway": {"jobs": [job, hidden, remote]}})
    found = {p["id"]: p for p in B.fetch("ashby", "codeway")}
    assert set(found) == {"x", "z"}                       # an unlisted posting is not a posting
    assert found["x"]["remote"] is False and found["z"]["remote"] is True
    assert found["z"]["location"] == "Barcelona, Istanbul"


def test_an_employment_type_in_the_location_field_is_not_a_place(monkeypatch):
    """Peak Games' board says "Full-time" where the city goes, on every posting."""
    canned(monkeypatch, {"https://api.lever.co/v0/postings/peakgames": [
        {"id": "a", "text": "Software Engineer, Backend (New Grad)", "workplaceType": "onsite",
         "categories": {"location": "Full-time", "allLocations": ["Full-time"]}, "hostedUrl": "u"},
        {"id": "b", "text": "Game Developer", "categories": {"allLocations": ["Istanbul", "Part-time"]}}]})
    a, b = B.fetch("lever", "peakgames")
    assert a["location"] == "" and b["location"] == "Istanbul"
    assert B.set_aside(a, FILTERS) == ""                  # not "in Full-time"


def test_workable_names_the_employer_and_skips_hidden_locations(monkeypatch):
    canned(monkeypatch, {"https://apply.workable.com/api/v1/widget/accounts/halcyongames": {
        "name": "Halcyon", "jobs": [{"shortcode": "2B5F", "title": "Game Developer", "telecommuting": False,
            "url": "https://apply.workable.com/j/2B5F", "published_on": "2025-12-01",
            "locations": [{"city": "Istanbul", "country": "Turkey", "hidden": False},
                          {"city": "Nowhere", "country": "X", "hidden": True}],
            "description": "<p>Unity</p>"}]}})
    [p] = B.fetch("workable", "halcyongames")
    assert p["location"] == "Istanbul, Turkey" and p["employer"] == "Halcyon" and p["text"] == "Unity"


def test_smartrecruiters_pages_and_fetches_the_text_only_when_asked(monkeypatch):
    page = lambda ids, total: {"totalFound": total, "content": [
        {"id": i, "name": f"Role {i}", "location": {"fullLocation": "Istanbul, , Turkey", "remote": False},
         "releasedDate": "2026-10-09T21:33:25.446Z", "company": {"name": "Wise"}} for i in ids]}
    asked = canned(monkeypatch, {
        "https://api.smartrecruiters.com/v1/companies/Wise/postings?limit=100&offset=0": page(["1", "2"], 3),
        "https://api.smartrecruiters.com/v1/companies/Wise/postings?limit=100&offset=2": page(["3"], 3),
        "https://api.smartrecruiters.com/v1/companies/Wise/postings/3": {"jobAd": {"sections": {
            "jobDescription": {"title": "Job Description", "text": "<p>Build payments</p>"},
            "qualifications": {"title": "Qualifications", "text": "<ul><li>Java</li></ul>"}}}},
    })
    found = B.fetch("smartrecruiters", "Wise")
    assert [p["id"] for p in found] == ["1", "2", "3"] and found[0]["location"] == "Istanbul, Turkey"
    assert not any("/postings/" in u for u in asked)       # no per-posting fetch until it is wanted
    assert B.details(found[2]) == "Job Description\nBuild payments\n\nQualifications\n- Java"


def test_recruitee_keeps_only_published_offers_and_appends_requirements(monkeypatch):
    canned(monkeypatch, {"https://ace.recruitee.com/api/offers/": {"offers": [
        {"id": 1, "title": "Engineer", "status": "published", "location": "Amsterdam", "remote": True,
         "careers_url": "https://ace.recruitee.com/o/engineer", "published_at": "2024-10-14 13:54:28 UTC",
         "description": "<p>About</p>", "requirements": "<p>Python</p>", "company_name": "ACE"},
        {"id": 2, "title": "Old", "status": "closed"}]}})
    [p] = B.fetch("recruitee", "ace")
    assert p["text"] == "About\n\nPython" and p["remote"] is True and p["posted"] == "2024-10-14"


def test_a_board_name_cannot_steer_the_request_somewhere_else():
    for bad in ("../../admin", "evil.com/x", "a b", "", "x" * 81, "attacker.example#"):
        with pytest.raises(B.BoardError):
            B.fetch("recruitee", bad)


def test_an_unexpected_shape_is_a_board_error_not_a_crash(monkeypatch):
    canned(monkeypatch, {"https://boards-api.greenhouse.io/v1/boards/x/jobs": {"jobs": [{"title": "no id"}]}})
    with pytest.raises(B.BoardError, match="shape"):
        B.fetch("greenhouse", "x")


@pytest.mark.parametrize("url, expected", [
    ("https://jobs.lever.co/cometgames/79b732cb-96d7", ("lever", "cometgames")),
    ("jobs.lever.co/peakgames", ("lever", "peakgames")),
    ("https://job-boards.greenhouse.io/goodjobgames/jobs/4968083003", ("greenhouse", "goodjobgames")),
    ("https://boards.greenhouse.io/embed/job_board?for=orbita", ("greenhouse", "orbita")),
    ("https://boards-api.greenhouse.io/v1/boards/cloudflare/jobs", ("greenhouse", "cloudflare")),
    ("https://jobs.ashbyhq.com/elevenlabs", ("ashby", "elevenlabs")),
    ("https://apply.workable.com/halcyongames/", ("workable", "halcyongames")),
    ("https://jobs.smartrecruiters.com/Wise/744000154784308-senior", ("smartrecruiters", "Wise")),
    ("https://ace.recruitee.com/o/engineer", ("recruitee", "ace")),
    ("https://apply.workable.com/j/2B5F012F37", None),      # a posting link that names no board
    ("https://www.linkedin.com/jobs/view/4440107602/", None),
    ("Comet Games", None),
])
def test_from_url(url, expected):
    assert B.from_url(url) == expected


def test_slugs_are_the_two_spellings_a_company_actually_uses():
    assert B.slugs("Comet Games") == ["cometgames", "comet-games"]
    assert B.slugs("ElevenLabs") == ["elevenlabs"]
    assert B.slugs("Nimbus AI Inc.") == ["nimbusai", "nimbus-ai"]
    assert B.slugs("Türk Telekom") == ["turktelekom", "turk-telekom"]


def test_detect_reports_who_owns_each_board_and_drops_empty_ones(monkeypatch):
    peak_pt = {"jobs": [{"id": 1, "title": "Clinic Director", "location": {"name": "Southlake, TX"},
                         "company_name": "Peak Physical Therapy", "absolute_url": "u", "content": ""}]}
    canned(monkeypatch, {
        "https://boards-api.greenhouse.io/v1/boards/peak/": peak_pt,
        "https://apply.workable.com/api/v1/widget/accounts/peak": {"name": "", "jobs": []},
    })
    hits = B.detect("Peak")
    assert len(hits) == 1
    assert hits[0]["employer"] == "Peak Physical Therapy"       # the reason a person confirms it
    assert hits[0]["sample"] == [{"title": "Clinic Director", "location": "Southlake, TX"}]


FILTERS = {"titles": ["engineer", "developer", "ai"], "exclude": ["senior", "lead"],
           "locations": ["istanbul", "turkey", "remote"]}


@pytest.mark.parametrize("title, location, remote, why", [
    ("Software Engineer (New Grad)", "Istanbul", False, ""),
    ("AI Content Producer", "İstanbul", False, ""),
    ("Senior Software Engineer", "Istanbul", False, "“senior” in the title"),
    ("2D Animator", "Istanbul", False, "not one of your roles"),
    ("Retail Assistant", "Istanbul", False, "not one of your roles"),   # "ai" is a word, not a substring
    ("Backend Developer", "Berlin", False, "in Berlin"),
    ("Backend Developer", "Remote", False, ""),
    ("Backend Developer", "Remote", True, ""),
    ("Backend Developer", "Remote - EMEA", False, ""),
    ("Backend Developer", "Europe, Remote", True, ""),
    ("Backend Developer", "Istanbul, Remote", True, ""),
    # remote from somewhere else is somewhere else
    ("Backend Developer", "United Kingdom, United States", True, "remote, but only in United Kingdom, United States"),
    ("Backend Developer", "Remote - US", False, "remote, but only in US"),
    ("Backend Developer", "London, Remote, Paris", True, "remote, but only in London, Paris"),
    ("Backend Developer", "", False, ""),                 # no location says nothing about the job
    ("3D Artist", "Full-time", False, "not one of your roles"),
])
def test_set_aside(title, location, remote, why):
    assert B.set_aside({"title": title, "location": location, "remote": remote}, FILTERS) == why


def test_without_remote_in_the_filters_a_remote_job_elsewhere_is_elsewhere():
    only_here = {"locations": ["istanbul"]}
    assert B.set_aside({"title": "Dev", "location": "Remote", "remote": True}, only_here) == "in Remote"
    assert B.set_aside({"title": "Dev", "location": "Berlin", "remote": True}, only_here) == "in Berlin"


def test_empty_filters_let_everything_through():
    assert B.set_aside({"title": "Anything", "location": "Mars"}, {}) == ""


# ---------- searches ----------

LI_CARD = '''<li>
  <div class="base-card" data-entity-urn="urn:li:jobPosting:4477156304">
    <h3 class="base-search-card__title">
          Software Engineer &amp; Tools
        </h3>
    <h4 class="base-search-card__subtitle"><a href="x">
          CBOT
        </a></h4>
    <span class="job-search-card__location">
          Istanbul, Istanbul, Türkiye
        </span>
    <time class="job-search-card__listdate" datetime="2026-10-08">3 days ago</time>
  </div></li>'''


def test_linkedin_cards_read_the_guest_search_page():
    [c] = B.linkedin_cards("<ul>" + LI_CARD + "<li><div>an ad with no job</div></li></ul>")
    assert c == {"id": "4477156304", "title": "Software Engineer & Tools", "location": "Istanbul, Istanbul, Türkiye",
                 "remote": False, "url": "https://www.linkedin.com/jobs/view/4477156304/",
                 "posted": "2026-10-08", "text": "", "employer": "CBOT"}


def test_linkedin_details_read_the_text_seniority_applicants_and_whether_it_is_closed(monkeypatch):
    page = '''<section><div class="show-more-less-html__markup relative">
        <p>Build <b>games</b>.</p><ul><li>Go</li></ul></div>
      <span class="num-applicants__caption">  Over 200 applicants </span>
      <h3 class="description__job-criteria-subheader">
          Seniority level
        </h3>
      <span class="description__job-criteria-text description__job-criteria-text--criteria">
          Entry level
        </span></section>'''
    monkeypatch.setattr(B, "_linkedin", lambda url: page)
    assert B.linkedin_details("1") == {"text": "Build games.\n- Go", "seniority": "Entry level",
                                       "applicants": "Over 200 applicants", "closed": False}
    monkeypatch.setattr(B, "_linkedin", lambda url: page + "No longer accepting applications")
    assert B.linkedin_details("1")["closed"] is True
    with pytest.raises(B.BoardError):
        B.linkedin_details("../etc")


def test_linkedin_search_pages_until_a_short_page_and_keeps_what_it_had_when_throttled(monkeypatch):
    def card(n):
        return LI_CARD.replace("4477156304", str(n))
    pages = {0: "".join(card(n) for n in range(10)), 10: card(10) + card(3)}
    asked = []

    def fake(url):
        asked.append(url)
        if "keywords=data" in url:
            raise B.Throttled("LinkedIn asked for a pause")
        return pages[int(url.rsplit("start=", 1)[1])]
    monkeypatch.setattr(B, "_linkedin", fake)
    found, why = B.linkedin_search(["software engineer", "data"], "Turkey", days=3)
    assert len(found) == 11 and why == "LinkedIn asked for a pause"
    assert "f_TPR=r259200" in asked[0] and "location=Turkey" in asked[0]
    # throttled before anything was found: that is a failed search, not an empty one
    with pytest.raises(B.Throttled):
        B.linkedin_search(["data"], "Turkey")


def test_workable_search_names_the_province_since_the_city_is_often_a_district(monkeypatch):
    job = {"id": "abc", "title": "Backend Developer", "url": "https://jobs.workable.com/view/x",
           "location": {"city": "Maslak", "subregion": "İstanbul", "countryName": "Turkey"},
           "created": "2026-10-05T09:00:00Z", "workplace": "hybrid", "description": "<p>APIs</p>",
           "requirementsSection": "<ul><li>Go</li></ul>", "company": {"title": "NewMind AI"}}
    asked = canned(monkeypatch, {
        "https://jobs.workable.com/api/v1/jobs?location=Turkey&pageToken=n2": {"jobs": [{**job, "id": "def"}]},
        "https://jobs.workable.com/api/v1/jobs?location=Turkey": {"jobs": [job], "nextPageToken": "n2"},
    })
    a, b = B.workable_search("Turkey")
    assert a == {"id": "abc", "title": "Backend Developer", "location": "Maslak, İstanbul, Turkey",
                 "remote": False, "url": "https://jobs.workable.com/view/x", "posted": "2026-10-05",
                 "text": "APIs\n\n- Go", "employer": "NewMind AI"}
    assert b["id"] == "def" and len(asked) == 2


def _answers(monkeypatch, *steps):
    """Stands in for urlopen: each step is a page, or an exception to raise."""
    naps, calls = [], []

    class Page:
        def __init__(self, text):
            self.text = text

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return self.text.encode()

    def urlopen(req, timeout=None):
        calls.append(req.full_url)
        step = steps[len(calls) - 1]
        if isinstance(step, Exception):
            raise step
        return Page(step)
    monkeypatch.setattr(B.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(B.time, "sleep", naps.append)
    monkeypatch.setattr(B, "LINKEDIN_GAP", 0)
    monkeypatch.setattr(B, "_throttled_until", 0.0)
    return calls, naps


def _http(code):
    return B.urllib.error.HTTPError("https://www.linkedin.com/x", code, "x", {}, None)


def test_linkedin_tries_a_timeout_or_a_5xx_once_more_but_not_a_second_time(monkeypatch):
    calls, _ = _answers(monkeypatch, TimeoutError("timed out"), "page")
    assert B._linkedin("https://www.linkedin.com/x") == "page" and len(calls) == 2
    calls, _ = _answers(monkeypatch, _http(503), "page")
    assert B._linkedin("https://www.linkedin.com/x") == "page"
    calls, _ = _answers(monkeypatch, _http(503), _http(502))
    with pytest.raises(B.BoardError, match="502"):
        B._linkedin("https://www.linkedin.com/x")
    assert len(calls) == 2
    calls, _ = _answers(monkeypatch, _http(404))                      # not worth asking twice
    with pytest.raises(B.BoardError):
        B._linkedin("https://www.linkedin.com/x")
    assert len(calls) == 1


def test_once_linkedin_throttles_every_other_call_fails_at_once_until_the_pause_is_over(monkeypatch):
    calls, naps = _answers(monkeypatch, _http(429), _http(429), "page")
    with pytest.raises(B.Throttled):
        B._linkedin("https://www.linkedin.com/x")
    assert len(calls) == 2 and naps == [15]
    with pytest.raises(B.Throttled):                                   # no request, no 15 s sleep
        B._linkedin("https://www.linkedin.com/y")
    with pytest.raises(B.Throttled):
        B.linkedin_details("123")
    assert len(calls) == 2 and naps == [15]
    monkeypatch.setattr(B, "_throttled_until", 0.0)                    # the pause is over
    assert B._linkedin("https://www.linkedin.com/z") == "page"
