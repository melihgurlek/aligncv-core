# AlignCV

Paste a job description. Get a tailored one-page resume PDF, an account of every choice, and a list
of what the job asks for that you cannot honestly claim.

Local, single user, no database, no build step, no accounts.

![A tailored draft beside its sources](docs/img/working.png)

## Why it exists

Anyone who applies to a lot of jobs rewrites their resume every time, and that is where fabrications
creep in. A number gets rounded up. A tool you touched once becomes a tool you know. Then someone
asks about it in an interview.

An LLM makes the rewriting quick and the fabricating quicker. So AlignCV does not ask the model to
be honest. It checks.

## What stops it from inventing things

You keep a **content bank**, `content.yaml`: everything you have actually done. The model may
reorder, cut, merge and reword what is in it. Then code, not a model, checks the answer
([`render.py`](aligncv/render.py)) and throws the whole response away when:

- a point cites a source that does not exist, or one that belongs to another job
- a number is not in the points it cites
- a technology from elsewhere in the bank shows up on a job that never used it
- a skill is not in the bank

The interface shows when wording has drifted: *Reworded from Orbita 1 · show original*.

**What this does not catch:** a tool the bank never mentions anywhere, written into a sentence. Only
the prompt stands against that. A rewording can also claim more than its source without adding a
number or a tool, which is why the original is one click away.

The bank also holds a **never-claim list**: corrections you have already made once. They go into
every request.

![The content bank](docs/img/content.png)

## Does it judge fit well?

It says which requirements you meet, partly meet or do not, and counts the verdict in code.
Measured on my own bank and postings:

- **30 of 36** requirement calls matched mine, up from 24 before the evaluation found errors in the
  prompt and in my content ([`eval_requirements.py`](scripts/eval_requirements.py)).
- A quick first read made the same apply-or-skip call as a full draft on **16 of 17** postings, and
  gave the same verdict on 11 ([`assess_check.py`](scripts/assess_check.py)). Two reads of the same
  posting agree on 13, so much of that gap is noise between neighbouring verdicts.

One person's postings are a small sample. The labelled data is private, so the scripts are here but
the numbers cannot be reproduced from this repository.

## Setup

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and an Anthropic, OpenAI or OpenRouter key.

```bash
uv sync
echo 'ANTHROPIC_API_KEY=...' > .env      # or OPENAI_API_KEY, or OPENROUTER_API_KEY

# LaTeX in one binary, no TeX Live install
curl -fsSL https://api.github.com/repos/tectonic-typesetting/tectonic/releases/latest \
  | grep -o 'https://[^"]*x86_64-unknown-linux-gnu.tar.gz' | head -1 \
  | xargs curl -fsSL -o /tmp/tectonic.tar.gz && tar xzf /tmp/tectonic.tar.gz -C .

uv run uvicorn aligncv.app:app            # http://127.0.0.1:8000
```

The bank belongs to a made-up person, Deniz Örnek. Replace it before you do anything else: open
**Your content** and describe what you did in plain language, or edit the YAML. If you fork this
and push, keep the fork private, because your bank holds your phone number.

A draft cost about 4 cents and took about 30 seconds on GPT-6 Sol, over 13 postings. Every model
call is logged to `usage.jsonl` with its tokens, cost and time.

## Using it

1. **New application.** Paste the posting, or send it from the page you are reading with the browser
   extension in `extension/`.
2. **Read why.** It says what it chose and what it cut.
3. **Check the fit.** What you can back up, what you cannot, and the words your resume never says.
4. **Adjust.** Edit any point, or ask: *"shorten the Orbita points"*.
5. **Cover letter and interview prep**, written from the same bank. Interview answers are
   checked like resume points. In a letter, anything the bank does not back is flagged, not removed.

## The Radar

It checks the public job boards of companies you choose (Greenhouse, Lever, Ashby, Workable,
SmartRecruiters, Recruitee) and searches Workable, filters for free, then reads what is left against
your bank and says what is worth applying to. A read costs about a cent.

```bash
uv run python -m aligncv.radar --notify   # check now
scripts/install-radar-timer.sh            # twice a day, as a systemd user timer
```

It can also search LinkedIn's public job pages. **That is off by default**: LinkedIn's User Agreement
forbids automated access. Turning it on is your decision.

## Tests

```bash
TECTONIC=$PWD/tectonic uv run pytest -q -n auto
```

254 tests. They compile real PDFs and read the text back out, because a font once dropped every
digit from the extracted text and nothing looked wrong.

## More

[Every screen and state](docs/screens.md) · [What was left out, and why](docs/backlog.md)

Built with Claude Code. Written for my own job search.
