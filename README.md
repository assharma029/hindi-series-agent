# Gaon Mein Gora — automated Hindi animated series

Writes, voices, illustrates and publishes a continuing animated Hindi story: 3 episodes a day to **YouTube, Instagram,
Facebook and Threads**, plus a one-tap **X** link in your inbox. Runs on GitHub's free servers. Cost: ₹0/month.

Each episode (2.5–3 min, 9:16): the AI writer continues the story from memory → 8 cartoon scenes (FLUX on Cloudflare)
→ Hindi character voices with emotion (edge-tts) → camera moves, cross-fades, English captions, music → published.

**What this is and isn't:** illustrated scenes with voiced characters; scenes get real AI motion (steps 4b/4c),
the rest get camera moves. No lip-sync: on multi-character cartoon scenes it looks wrong with every free tool. Was: a "motion comic" — illustrated scenes with camera movement and voiced characters. Characters do
not walk/lip-sync; that needs a paid video model (~₹1–2k/month) and can be added later as one file.

---

## 0. Before you start — accounts you'll create

All free, no card. Use ONE new Gmail for everything so it's tidy (e.g. `gaonmeingora@gmail.com`).

| Step | Account | For |
|---|---|---|
| 1 | Google (Gmail) | everything below |
| 2 | GitHub | hosting + running the agent |
| 3 | Google AI Studio + Groq | writing the episodes |
| 4 | Cloudflare | the cartoon images |
| 5 | YouTube channel + Google Cloud project | YouTube uploads |
| 6 | Facebook profile + Meta developer app | Instagram / Threads / Facebook |
| 7 | Instagram (Creator) | Reels |
| 8 | Threads | Threads posts |
| 9 | Facebook Page | Facebook Reels |
| 10 | Supabase | temporary public hosting (Meta fetches the video from a URL) |

Keep a text file `my-keys.txt` open and paste every value into it as `NAME=value`. You'll copy it into `.env` (your PC) and
into GitHub Secrets (cloud) at the end. Delete it when done.

**Install on your PC:** Python 3.11+ (python.org, tick *Add to PATH*), FFmpeg (gyan.dev → essentials zip → add `bin` to PATH),
and GitHub Desktop (desktop.github.com). Unzip this project to a simple folder. In a terminal inside it: `pip install -r requirements.txt`.

---

## 1. Gmail
accounts.google.com/signup → create. Verify with a phone.

## 2. GitHub
github.com/signup → create with the Gmail. Then **+ → New repository** → name `hindi-series-agent` → **Private** → Create.
Leave the page open; you'll upload later (step 12).

## 3. AI writer keys (2 min)
* **Gemini:** aistudio.google.com/apikey → Create API key → **Create in new project** → copy → `GEMINI_API_KEY=`
* **Groq (backup):** console.groq.com/keys → Create API key → `GROQ_API_KEY=`

## 4. Cloudflare — images (5 min)
1. dash.cloudflare.com → sign up → verify email (skip "add a website").
2. The URL now contains your account id: `dash.cloudflare.com/<32-hex-characters>/...` → `CF_ACCOUNT_ID=`
3. Profile icon (top right) → **My Profile → API Tokens → Create Token** → name `series-images` → in Policies pick
   **Workers AI** → leave *No expiration* → **Continue to summary → Create Token** → copy → `CF_API_TOKEN=`
   (10,000 free neurons/day ≈ 170 images; an episode uses 8.)

## 4b. Hugging Face - character motion, small free quota (5 min, optional)
Scenes get real image-to-video motion (characters talk, gesture, blink) from free GPU Spaces.
1. huggingface.co/join -> sign up -> verify email.
2. Avatar -> **Settings -> Access Tokens -> Create new token** -> type *Read* -> name `series` -> copy -> `HF_TOKEN=`
3. The free quota is tiny (about 5 GPU-minutes per rolling 24 h = a few clips), so this is only the backup for scenes
   Kaggle (4c) could not do. HF PRO ($9/month, 40 min/day) would cover every scene on its own.
4. Check a Space works: `python scripts/probe_space.py Lightricks/ltx-video-distilled` -> should end with `USABLE`.
   Spaces change; if one stops working, swap the name in `config.yaml -> series.motion.spaces`.

## 4c. Kaggle - character motion for every scene (10 min, recommended)
Kaggle gives 30 free GPU-hours a week; an episode needs about 15 minutes, so all 8 scenes of all 3 daily episodes
get real motion. The GitHub run sends the scene images to a private Kaggle "kernel" under your account, waits, and
downloads the clips. Nothing to click day-to-day.
1. kaggle.com -> **Register** with the project Gmail -> verify email.
2. Avatar -> **Settings** -> **Phone verification** -> verify (required: without it kernels have no internet or GPU).
3. Same page -> **API** -> **Create New Token** -> copy the token (shown once) -> `KAGGLE_API_TOKEN=`.
   Your Kaggle **username** is in your profile URL (kaggle.com/<username>) -> `KAGGLE_USERNAME=`.
4. Also needs Supabase (step 10): images travel to Kaggle through the public bucket and are deleted afterwards.
5. Test from your PC: `python scripts/test_kaggle.py` -> animates one test image on Kaggle (~10 min the first time:
   the model is downloaded on Kaggle's side) and saves `kaggle_test.mp4`. Watch progress at kaggle.com/code (Your Work).
Notes: Kaggle sessions occasionally queue for a few minutes at busy hours; the run waits up to `timeout_min`
(config.yaml) and otherwise falls back to Hugging Face / camera moves, so an episode always goes out.
Kaggle's free GPUs are intended for data-science notebooks; this use is light (about 5 h of the 30 h/week) but
their rules could change — the Hugging Face and camera-move fallbacks stay in place.

## 5. YouTube (25 min)
1. youtube.com → avatar → **Create a channel** → name it. Then youtube.com/verify → verify by phone (needed for thumbnails).
2. console.cloud.google.com → **Select a project → New Project** → `series-agent` → Create → make sure it's selected.
3. **APIs & Services → Library** → search *YouTube Data API v3* → **Enable**.
4. **Google Auth Platform → Branding** (older consoles: *OAuth consent screen*): App name `Series Agent`, support email = your
   Gmail, developer contact = your Gmail → Save. If it asks for home page / privacy / terms links, you can use
   `https://www.youtube.com` for all three and add `youtube.com` under Authorized domains.
5. **Google Auth Platform → Audience** → *Test users* → **Add users** → your Gmail → Save.
6. **Clients → Create client → Desktop app** → Create → **Download JSON** → rename to `client_secret.json` → put it in the project folder.
7. Terminal: `python scripts/get_youtube_token.py` → browser opens → pick the Gmail → **Advanced → Go to Series Agent (unsafe)**
   (it's your own app) → tick both boxes → Continue. The terminal prints `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`.
   If the browser ends on "localhost refused to connect", run `python scripts/get_youtube_token.py --manual` instead.
8. **Important — stop the token expiring in 7 days:** Audience → **Publish app** → Confirm. If it shows "verification issues",
   choose *continue without verification* (that's only for apps with other users).
9. YouTube may mark API uploads as private until you pass a free audit: support.google.com/youtube/contact/yt_api_form
   (say it's a personal tool uploading your own animated series to your own channel). Not required — the first channel we
   set up uploaded publicly without it — but file it if your videos land as private.

## 6. Meta developer app (20 min) — one app serves Instagram, Threads and Facebook
1. You need a **Facebook profile** to be the developer. A brand-new profile is often blocked with "you can't make this change
   at the moment"; if that happens use an existing personal profile for the developer account — the Page/Instagram can still be
   separate. developers.facebook.com → **Get Started** → register → verify.
2. **My Apps → Create App** → use case *"Manage messaging & content on Instagram"* (or app type **Business**) → name
   `Series Agent` → Create. The My Apps card shows **App ID** → `IG_APP_ID=`. **App settings → Basic → App secret → Show** → `IG_APP_SECRET=`.
3. **Business portfolio:** Use cases → Instagram → "API setup with Unified login" says a portfolio is mandatory →
   **+ Business portfolio → Create new** → name `Series Agent`.
4. Add the other two use cases now: **Use cases → Add use case** → *Access the Threads API*, and *Manage everything on your Page*.
   In the Page use case → Customize → Permissions → make sure `pages_show_list`, `pages_manage_posts`, `pages_read_engagement`
   are listed (click Add if not). Also add **business_management** in the same list.

## 7. Instagram (15 min)
1. Phone: create the Instagram account → Profile → ☰ → Settings → scroll to **For professionals → Account type and tools →
   Switch to professional account → Creator**.
2. Developer dashboard → **App roles → Roles → Add Instagram Testers** → the username. Phone: Instagram → Settings →
   Website permissions → Apps and websites → **Tester invites → Accept** (or instagram.com/accounts/manage_access).
3. Use cases → Instagram → **API setup with Unified login** → section 2 **Generate access tokens → Add account** → log in as the
   Instagram account → authorise. If "Generate token" complains about a configuration, click **Create new configuration** first
   (pick the Instagram account; set Advertising account to none; Save). Then **Generate token** → copy → `IG_ACCESS_TOKEN=`.
   The numeric id shown next to the account → `IG_USER_ID=`. Add `IG_GRAPH_BASE=https://graph.facebook.com`.
   This token does not expire.
4. Check (terminal, one line):
   `python -c "import requests,sys;print(requests.get('https://graph.facebook.com/v21.0/'+sys.argv[1],params={'fields':'id,username','access_token':sys.argv[2]}).json())" IG_USER_ID IG_ACCESS_TOKEN`
   → should print your username.

## 8. Threads (10 min)
1. Phone: open the Threads app → log in with the Instagram account → profile created.
2. Dashboard → Use cases → **Access the Threads API → Customize → Settings → Threads testers → Add** → username.
   Phone: Threads → Settings → Account → **Website permissions → Invites → Accept**.
3. Same page → **Generate access token** → log in as the Threads account → copy.
4. `python scripts/get_threads_id.py TOKEN` → prints `THREADS_USER_ID=` and `THREADS_ACCESS_TOKEN=`.
   Threads tokens last 60 days; the Maintenance workflow renews them (step 12.6).

## 9. Facebook Page (15 min)
1. facebook.com/pages/create → name it like the series → Create.
2. Put it in the portfolio: business.facebook.com/settings → Accounts → **Pages → Add → Add a Page** → pick it.
3. Get a Page token via the portfolio (the only route that worked reliably):
   developers.facebook.com/tools/explorer → **Meta App**: Series Agent → **User or Page**: Get User Access Token →
   **Add a Permission**: tick `pages_show_list`, `pages_manage_posts`, `pages_read_engagement`, **`business_management`** →
   **Generate Access Token** → pop-up → **Edit settings** → *Opt-in for all current and future pages* → Next → Save → copy the token.
4. `python scripts/get_facebook_page.py TOKEN` → prints `FB_PAGE_ID=` and `FB_PAGE_ACCESS_TOKEN=` (does not expire).
   If it says "No Pages found", log into the Explorer as the Facebook profile that is **full-control admin of the portfolio**
   and repeat step 3.

## 10. Supabase — public hosting (10 min)
Instagram/Threads/Facebook fetch the video from a public URL; the file is deleted right after.
1. supabase.com → Start your project → sign up → **New project** `series-agent`, any DB password, region **Mumbai** → Create (2 min).
2. **Storage → New bucket** → `reels` → **Public bucket ON** → Create.
3. **Storage → Configuration → S3** → **New access key** → copy both. Note the endpoint. Your project ref is in the URL.
   ```
   S3_ENDPOINT_URL=https://PROJECTREF.storage.supabase.co/storage/v1/s3
   S3_BUCKET=reels
   S3_ACCESS_KEY_ID=...
   S3_SECRET_ACCESS_KEY=...
   S3_PUBLIC_BASE_URL=https://PROJECTREF.supabase.co/storage/v1/object/public/reels
   S3_REGION=ap-south-1
   ```

## 11. Test on your PC (do this before the cloud)
1. Copy `.env.example` → `.env` (Notepad: Save As → `".env"` with quotes). Paste all `NAME=value` lines from `my-keys.txt`.
2. Optional but recommended: put a free upbeat sitar/flute track at `assets/music.mp3` (pixabay.com/music, no attribution needed).
3. Read `series.yaml` — premise, characters, voices, art style — and edit anything you want. It's the whole creative brief.
4. `python series_agent.py --dry-run` → prints episode 1 as JSON (Hindi lines + image prompts). Read it.
5. `python series_agent.py --no-upload` → renders `output/series/ep001-….mp4` (~5 min). Watch it with sound.
   Not happy? Edit `series.yaml`, reset memory (`Set-Content state\series.json '{"episodes": [], "arc": [], "arc_from": 0}'`), rerun.
6. `python series_agent.py` → publishes episode 1 to all four platforms. Check each profile.

## 11b. Check every key: `python scripts/check_keys.py`
Prints OK/FAIL per service. After step 12 run the same check on GitHub (Actions -> Run workflow -> mode `check-keys`)
and compare: a key that is OK locally but FAIL on GitHub was pasted wrongly into GitHub Secrets.

### How the daily schedule works (v3)
- **prepare.yml** runs once at 06:37 IST: writes and renders the day's 3 episodes (with Kaggle motion, while its GPU queue is
  short) and parks them in your Supabase bucket. ≈ 60–90 min.
- **series.yml** runs at 10:07 / 16:07 / 22:07 IST: downloads the oldest queued episode and posts it. ≈ 5 min.
  If nothing is queued (prepare failed), it renders on the spot instead, so a slot is never skipped.
- To run by hand: Actions → "prepare" → Run workflow (count 1–3); Actions → "publish" → Run workflow (mode `publish-queued`).

## 12. Put it on GitHub (15 min)
1. GitHub Desktop → **Clone a repository → GitHub.com → hindi-series-agent** → Clone.
2. In File Explorer, turn on *View → Show → Hidden items*. Copy everything from the unzipped project into the clone folder
   (including `.github`). **Never copy `.env` or `client_secret.json`** — `.gitignore` blocks them anyway.
3. GitHub Desktop: Summary `initial upload` → **Commit to main** → **Publish/Push origin**. Confirm the repo shows `.github`, `agent`, `scripts`, `state`.
4. Repo → **Settings → Secrets and variables → Actions → New repository secret** — one per line of `.env` (22 in total).
5. **Actions** tab → enable workflows → **Hindi animated series → Run workflow** → mode `no-upload` → green tick → download the
   artifact and watch. Then run with `publish`. From then on it runs 10:07 / 16:07 / 22:07 IST.
6. Threads token auto-renewal: avatar → Settings → Developer settings → Fine-grained tokens → Generate (this repo only,
   *Secrets: Read and write*) → add as secret `GH_PAT`.
7. X posts: each episode adds a "Post on X" link to a GitHub Issue assigned to you; you get an email, tap, press Post.
   (X's API is pay-per-use, so posting there is one tap by you.) Make sure GitHub notifications email is on.
8. Delete `my-keys.txt`.

---

## Day-to-day
* **Change the story:** edit `series.yaml` on GitHub → Commit. Applies from the next episode. Memory is `state/series.json`.
* **Skip/undo an episode:** delete the last entry in `state/series.json` and the numbering continues correctly.
* **Pause:** Actions → the workflow → ⋯ → Disable.
* **Something red in Actions:** click the failed step; the log says which key/service failed.

## Free-tier limits (3 episodes/day)
| Service | Limit | We use |
|---|---|---|
| GitHub Actions | 2,000 min/month (private repo); unlimited for a public repo | ~2,200 with Kaggle motion -> make the repo **public** (Settings -> General -> Danger Zone -> Change visibility). It holds no secrets. |
| Cloudflare Workers AI | 10,000 neurons/day | ~1,400 |
| Gemini / Groq | per-minute + daily free quotas | 3–6 calls/day |
| YouTube API | 6 uploads/day | 3 |
| Instagram / Threads / Facebook | 25 / 250 / 25 posts/day | 3 each |
| Supabase | 1 GB, 50 MB/file | ~25 MB, deleted after each post |
| Kaggle | 30 GPU-hours/week | ~5 h |

## Known issues
* Meta sometimes silently blocks a new app for a day or two ("API access blocked, subcode 5258005"). Nothing to fix; set the
  affected platform `enabled: false` in `config.yaml` meanwhile and re-enable after the one-line check in step 7.4 passes.
* Gemini returns 429 when several runs happen in a burst; the agent retries and falls back. Spread manual tests out.
* Pollinations and Gemini image generation are optional fallbacks and currently need paid credits; Cloudflare is the real source.

## 13. Learning loop (weekly, automatic)
Every Sunday the **Weekly performance review** workflow pulls the last 28 days of YouTube numbers (views,
average view %, subscribers, retention curve) and Instagram insights for the published episodes, scores each
against the channel median, and writes `state/weights.json` and `state/learnings.md` — plain-language lessons
the story writer reads next time (where viewers drop off, which characters and settings carry the best
episodes, the best length and posting slot) — plus a report issue. Nothing is learned below 6 episodes with
numbers; `LEARNING=off` pauses it. One-time: re-run `python scripts/get_youtube_token.py --manual` (it now
also asks for the read-only Analytics scope) and update `YT_REFRESH_TOKEN`; until then views, likes and
Instagram are used. Try it: Actions → Weekly performance review → Run workflow → `dry-run`.
