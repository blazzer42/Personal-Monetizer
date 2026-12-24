# Personal Monetizer — Automated US Finance Content Engine for X

Automated Python pipeline powered **100% by Google Gemini (`google-genai`)** and top-starred open-source GitHub skills & libraries. It monitors US finance trends, writes human-sounding storytelling threads, plots real **Chart.js** data visualizations rendered as Retina PNGs via Playwright, verifies numbers with **`yfinance`**, and audits every draft + PNG visually through a **Gemini Vision Content Creator Critic**.

Built to scale smoothly across 3 monetization phases (`MONETIZATION_STAGE`):
1. **`growth`** — Free high-engagement X posts & charts to grow followers and reach X Subscriptions eligibility.
2. **`x_subscriptions`** — Paired free viral threads + **X Subscriber-Only Deep Dives**.
3. **`substack_bundle`** — Adds full **Substack Markdown articles** (free intro + `<!-- PAYWALL -->` paid deep dive).

---

## Reused Open-Source GitHub Repos & Skills

Instead of reinventing prompts and charting engines from scratch, this repo integrates battle-tested open-source projects:

| Area | GitHub Repo | Role in Pipeline |
|---|---|---|
| **Trend Discovery** | [`mvanhorn/last30days-skill`](https://github.com/mvanhorn/last30days-skill) | Multi-source 30-day trend mining (Reddit, X, HN, Polymarket, FXMacroData, Web) in `.agents/skills/last30days/` |
| **Human Voice** | [`blader/humanizer`](https://github.com/blader/humanizer) | Strips 24+ AI writing tells and enforces natural human cadence (`.agents/skills/humanizer/`) |
| **X Growth & Copy** | [`coreyhaines31/marketingskills`](https://github.com/coreyhaines31/marketingskills) | X algorithm ranking mechanics (`x-algorithm.md`) & copywriting frameworks (`.agents/skills/social/`, `copywriting/`) |
| **Design & Charts** | [`nextlevelbuilder/ui-ux-pro-max-skill`](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) + [`chartjs/Chart.js`](https://github.com/chartjs/Chart.js) | UI/UX contrast/typography rules (`.agents/skills/ui-ux-pro-max/`) + offline vendored Chart.js v4 (`config/templates/vendor/chart.umd.min.js`) |
| **Finance Fact-Check** | [`ranaroussi/yfinance`](https://github.com/ranaroussi/yfinance) + [`himself65/finance-skills`](https://github.com/himself65/finance-skills) | Free live Yahoo Finance stock/ETF metrics for automatic Fact-Checking (`.agents/skills/yfinance-data/`, `company-valuation/`, `earnings-recap/`) |

---

## Multi-Agent Pipeline Flow

1. **Multi-Source Ingestion**: Substack RSS + Reddit `top/week` RSS + X scraper + `last30days` finance trend queries, deduplicated via `data/history.json`.
2. **Idea selection**: scout, research and side-by-side comparison (see *How ideas are chosen*).
3. **Live Market Grounding (`yfinance`)**: Fetches real Yahoo Finance price, YTD/1Y returns, market cap, P/E, and margins for mentioned tickers.
4. **Human Storytelling Writer**: Uses Gemini + `humanizer` + `x-algorithm.md` guidelines to craft scroll-stopping, authentic English threads with reply triggers.
5. **Chart step** (`chart_data.py`, `chart_render.py`, `visual_generator.py`): Gemini picks the angle but cannot supply a number. Every drawn value must point to a source sentence, a verified data point or a Yahoo Finance metric, or come from an official series (FRED, price history) that code downloads. Unsourced values are refused. So are points that cannot be compared (a fall since the peak beside a rise over one year, a total beside one of its parts). `chart_review.py` then asks Gemini to quote the source for each point and to confirm the period, the definition and every claim of the text; any doubt means no chart. If nothing honest is left, or if the topic is a fact or a story, `illustration.py` draws the subject from a bundled set of objects ([Noto Emoji](https://github.com/googlefonts/noto-emoji), Apache 2.0) recoloured in the chart blues, at no cost per image. Images are `1080x1350` for posts and threads, `1200x675` for articles, rendered at 2x.
6. **Fact-Checker Agent**: Audits every claim and plotted number against primary sources and live `yfinance` snapshots.
7. **Multimodal Content Creator Critic (Gemini Vision)**: Visually inspects the **actual rendered PNG** alongside the copy (scoring Human Voice, Visual Scroll-Stop, Engagement Potential, and Clarity) and automatically triggers a revision loop if `overall_score < MIN_CRITIC_SCORE` or AI tells/visual glitches are detected.
8. **Human-in-the-Loop Delivery**: Exports JSON, Markdown, Retina PNGs, and a 1-click Copy interactive review dashboard (`data/drafts/YYYY-MM-DD/index.html`) + Discord/Telegram notifications.

---

## Quick Start (Local)

### 1. Setup virtual environment
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

### 2. Configure `.env`
```bash
cp .env.example .env
# Add your GEMINI_API_KEY (and optional Discord/Telegram webhook)
```

### 3. Launch the Interactive Workflow Studio (Recommended)
```bash
./start_studio.sh
# Then open http://127.0.0.1:8000 in your browser
```
From the **Workflow Studio** web interface you can:
- Toggle **Auto-Hunt ON/OFF** (automatically hunts fresh ideas every 1h–6h whenever your computer is open).
- Click **Chasser des idées** (parallel scraping, then the selection described in *How ideas are chosen*, with a live **Stop** button).
- Click **Générer Texte + Chart PNG** individually on any queued idea to run `yfinance` + Human Writer + Chart.js Retina PNG + Fact-Checker + Gemini Vision Critic on demand.

### 4. Preview Chart.js Retina PNGs offline via CLI (zero API credits)
```bash
python src/main.py --demo-visual
```
Open `data/drafts/YYYY-MM-DD/index.html` in your browser to inspect the rendered Chart.js PNGs, Fact-Check badges, Critic scores, and copy tweets in 1 click.

### 4. Run the live Gemini pipeline
```bash
# Phase 1: Free growth posts
python src/main.py --stage growth

# Phase 2: Free teaser + X Subscriber-Only bonus
python src/main.py --stage x_subscriptions

# Phase 3: X posts + X Subscriber bonus + Substack paid article draft
python src/main.py --stage substack_bundle
```

---

## GitHub Pages + GitHub Actions (Free Cloud Mode)

`.github/workflows/pipeline.yml` runs **every morning** (hunt + draft the 2 best ideas; three start times, `08:17`, `09:47` and `12:17 UTC`, because GitHub delays or drops scheduled runs, and only the first success does the work) plus a hunt at `15:17` and `19:17 UTC` on weekdays, on **Python 3.12**, persists state & PNG charts on the `gh-pages` branch, and publishes the **Workflow Studio** web UI automatically:
1. Add `GEMINI_API_KEY` (and optional `WEBHOOK_URL`) in **Settings → Secrets and variables → Actions**.
2. Run **Actions → Financial Content Pipeline → Run workflow** once (`action=hunt` or `deploy_only`) to create the `gh-pages` branch.
3. Go to **Settings → Pages → Build and deployment → Branch**: select **`gh-pages`** / **`(root)`** → **Save**.
4. Open `https://<your-username>.github.io/Personal-Monetizer/` and paste a **GitHub Fine-Grained Token** (*Actions: Read and write* on this repo only) in the top bar to trigger **Hunt** / **Generate** buttons directly from the web page while keeping `GEMINI_API_KEY` safe in GitHub Secrets.
5. Protect the site with a code: see [Private access](#private-access). Without it, everything published is readable by anyone.

### Use it from your phone (PC off)

Everything runs on GitHub Actions; the phone app (`src/web/phone`) shows the result and triggers runs. The local studio (`src/web/static/index.html`, served by `start_studio.sh`) is a separate page.
1. Open the Pages URL in Safari (iPhone) or Chrome (Android) → **Share → Add to Home Screen**. It opens full screen like an app.
2. Paste the fine-grained token once (Réglages, top right).
3. **À publier**: drafts that passed the quality check, newest first. The ones the critic has doubts about are folded under *À revoir* with the reason, and drafts older than 3 days are folded below.
4. Open a draft to see the chart, edit the text (saved by itself), rewrite it in one tap, or publish. **Publier** opens the share sheet with the text and chart. Confirm with one tap and the next draft is on screen.
5. For a thread, or to add the source link: paste the link of your post, and each reply opens already placed under it.
6. **Idées**: type a topic in a sentence and it is researched and drafted. Ideas found by the app are listed below.
7. **Publiés**: type each post's results the next day. The best performers are fed back into the topic judge and the writer.
8. **Réglages**: how many posts are drafted each morning, and which sources are searched.

How an action travels: a tap is saved on the phone and shown as done at once, then sent as a workflow run. Quick actions made within a few seconds (published, discarded, edited, results) share one `action=batch` run. The phone keeps an action until a `state.json` with a newer `built_at` is online, so nothing flickers back, and it sends again any run that GitHub cancelled. Runs wait in line thanks to `concurrency.queue: max`.

Brand assets (logo in the chart style) are in `brand/`.

No paid X API needed for this flow. The local studio keeps the API auto-publish for when you have a key.

### Private access

GitHub Pages cannot ask for a password, so the site is published **encrypted** and the phone app decrypts it with your code (AES-256-GCM, key derived with PBKDF2, 600,000 rounds). Drafts, charts, ideas, history, run logs and the texts sent by the phone are all covered. What stays public: the code of this repo, the names and times of the runs.

1. **Settings → Secrets and variables → Actions → New repository secret**, name `STUDIO_CODE`. The encrypted files can be downloaded by anyone, so a short code could be guessed by trying them all: use five random words (at least 12 characters, not only digits). Keep it in a password manager: **nobody can recover it**.
2. Run **Actions → Financial Content Pipeline** once with `action=deploy_only`. The app now asks for the code, once per device. *Réglages → Verrouiller sur ce téléphone* asks for it again.
3. Run **Actions → Erase public history** and type `EFFACER`. It deletes the readable versions published before, the old runs, their logs and artifacts. It cannot be undone. The current data is kept.

- **Change the code**: put the new one in `STUDIO_CODE` and the old one in `STUDIO_CODE_PREVIOUS`, run `deploy_only`, then delete `STUDIO_CODE_PREVIOUS`.
- **If the secret is missing or wrong** once the site is encrypted, runs stop before publishing anything.
- **Read the log of the last run**: in a checkout of `gh-pages`, `STUDIO_CODE=… python <main checkout>/scripts/vault.py open .`, then open `run.log`.

## Shared VPS Deployment (Docker Compose)

To share the live instant Workflow Studio with a teammate/co-founder on a VPS (with password protection and 24/7 Auto-Hunt):
```bash
cp .env.example .env
# Fill GEMINI_API_KEY, STUDIO_USERNAME, and a strong STUDIO_PASSWORD in .env
docker compose up -d --build
```
The Studio is served on port `8000` (put behind Caddy/Nginx with HTTPS) and persists all ideas, history, and Chart.js PNGs in `./data`.

## Daily loop from the phone (v3)

- **Sunday 09:00 UTC**: the workflow builds "the N charts that explained the week" as a Substack draft from the week's best posts.
- Set `newsletter_url` in `config/strategy.json` (or `substack_publication_url` in the account) so link replies point to the newsletter.
- `GEMINI_MAX_CALLS` (default 90) caps Gemini calls per run.

## How ideas are chosen

1. **Scout**: every fresh post is read (one author at a time, so a busy news feed cannot fill the list), up to 16 stories are shortlisted and their articles opened. The 8 best go on, readable articles first.
2. **Research**: facts are taken from the article. Code checks each figure against the page it comes from. A fact without figures needs a passage copied from its source. No verified fact, an article older than 45 days or a title with an unknown figure = rejected.
3. **Compare**: one editor scores the surviving ideas side by side; the final score is computed in code. The bar is 7/10. The activity log says why ideas were rejected.
4. **Evergreen**: when the news is not enough, subjects from `config/evergreen.json` (history, mechanisms, true stories, read from Wikipedia, with a copy in `config/evergreen/pages.json`, CC BY-SA 4.0, in case Wikipedia refuses the request) go through the same steps. Each is used once. If nothing reaches the bar, the best sourced idea is returned. Only a technical failure ends a hunt without a subject, and it is reported as such.

**Scope**: hunts for @EquityOpenLab keep only financial markets and macroeconomics (stocks, bonds, rates, currencies, commodities, housing, inflation, jobs, public debt, household wealth). `MARKET_SCOPE` in `src/processors/topic_judge.py` is sent at every step, and code refuses a topic whose title and facts name no market or economic quantity. Ideas you type yourself are not limited.

`GEMINI_SEARCH_MODEL` (empty by default) turns on Google Search for research. It needs a Gemini key with billing.

**Review of drafts**: each sentence of a post is compared with its sources. The model must quote its proof and code looks for that quote. A cause, a forecast or a general rule the source does not state keeps the draft in "À revoir" (6/10 at most). The reviewer gives five whole marks and the overall score is computed in code; the bar is `MIN_CRITIC_SCORE` (7.5).

At most one AI story per hunt. In the daily automatic run, a draft under `MIN_CRITIC_SCORE` or with an unconfirmed figure goes back to the ideas with the reason. `GEMINI_EDITOR_MODEL` (default `gemini-3.5-flash`) chooses the ideas and writes the posts.

## Several accounts

Tap the account name at the top of the phone app to switch account, edit one or create another (name, subject, keywords, tone, colour, X handle, Substack, feeds).

- Each account has its own ideas, drafts, results, sources, tone, colour and links. An empty field never falls back to the main account.
- `config/accounts.json` holds the accounts of the repository. Those created on the phone are saved in `data/accounts/<id>/profile.json`, published encrypted with the drafts and restored by the next run.
- The finance rules, examples and feeds apply to the main account only (`AccountProfile.markets`). The others get the general prompts of `src/processors/themes.py`, limited to their subject.
- `content_mode: "stories"` makes an account tell true stories instead of the news. Nothing is scraped: hunts read the pages of `sources.wikipedia_pages`, each once, then pages suggested by Gemini. The copies in `config/evergreen/stories.json` (CC BY-SA 4.0) are used when Wikipedia refuses a request. The storytelling rules are in `src/processors/stories.py` and `writer_system_stories` (`config/prompts.json`). The writer and the fact-checker get the passages around every proof, and a sentence that says more about a person than the source does is refused.
- Automatic runs are off for a new account. Turn them on in **Réglages**: scheduled runs then handle the accounts one after the other. `GEMINI_MAX_CALLS` applies to each, but the Gemini quota is shared.
- X allows up to 10 accounts with distinct purposes, and forbids posting the same or similar content on several of them.

## Running Tests

```bash
pytest -v                               # also runs the phone app tests when Node is installed
node --test tests/phone/core.test.js    # phone app only
```
