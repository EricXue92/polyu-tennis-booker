# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A single-purpose script that books a PolyU tennis court 7 days ahead, every
morning at 08:30 HKT. Runs as a GitHub Actions `workflow_dispatch` job
triggered daily by a Cloudflare Worker (entrypoint `book-tennis`, defined in
`pyproject.toml`).

**Booking is active.** It was paused 2026-11-22 → 2026-12-13 for the exam
period (`BOOKING_PAUSED` in `src/config.py`) and resumed at the owner's
request; the first run after the pause is 2026-12-14, target 2026-12-21. To
pause again for a closure, set `BOOKING_PAUSED = True` on main: the daily run
then logs `booking is paused` and exits 0 without logging in, booking or
emailing, while the Worker still triggers it and the watchdog stays quiet. A
dry run is not paused, so verify login with one before resuming.

## Commands

```bash
uv run playwright install chromium        # one-time browser install
uv run book-tennis --dry-run --skip-sleep # local end-to-end (needs POLYU_USERNAME/POLYU_PASSWORD)
uv run book-tennis --dry-run --skip-sleep --target-date 2026-09-19  # exercise a weekend (dual-account) rule
```

Manual workflow trigger (use after watchdog issue, or to test on a branch):

```bash
gh workflow run "Daily Tennis Booking" -f dry_run=false -f skip_sleep=true
gh workflow run "Daily Tennis Booking" --ref <branch> -f ...   # CF Worker only triggers main; use --ref for branch tests
gh workflow run "Daily Tennis Booking" -f dry_run=true -f skip_sleep=true -f target_date=2026-09-19  # verify a specific target date
gh run watch <id> --interval 15 --exit-status                  # block until done
```

`--dry-run` stops before any cell-click (it verifies login + bootstrap only).
`--skip-sleep` runs immediately instead of waiting until 08:30 HKT — and also
skips the warmup; after 08:30, `dry_run=true skip_sleep=false` exercises the
warmup path too, since every sleep is then 0.

Cloudflare Worker (trigger + watchdog): `cd infra/cloudflare-worker`, then
`npx wrangler deploy` / `npx wrangler tail`; PAT rotation and local cron
testing are in its `README.md`.

## Architecture

`src/booker.py:run` picks the active accounts for the target date
(`active_jobs`), does a Playwright login for each at 08:29 (concurrently, one
browser context per account), extracts session state (cookies + CSRFToken +
fbUserId) via `bootstrap_http_client`, closes the browser, warms each
account's connection pool (`warm_all`), and at 08:29:59.5 hands off to
`src/http_booker.py:book_via_http` once per account via `book_all`
(`asyncio.gather`; one `AccountResult` per account, exit 0 via `overall_rc`
only if every account booked) together with a `wait_for_trigger` coroutine
that sleeps to 08:30:00.000 — the flow pre-clicks, awaits it, then submits.

That orchestrator **skips search** and runs two phases over the
`(slot rule × TENNIS_FACILITIES)` candidate set. Phase 1 fires every
candidate's `cell_click()` concurrently (re-firing timed-out candidates if
none was ACCEPTED). Phase 2 groups ACCEPTED cells by `(start, end)` time-slot
preserving rank order, fires each group's `submit()` concurrently, and
**staggers** the groups. The winner is the lowest-rank SUCCESS across all
groups. The client (`src/http_client.py`) issues the POSTs (make_book.do,
make_book_submit.do) over raw httpx — no Playwright on the hot path.
(`PolyUHttpClient.search()` exists for diagnostics only.)

**History.** `docs/incidents.md` is the dated incident log; rules below cite
it as `[YYYY-MM-DD]` — read the cited entry before changing that rule. Design
rationale through 2026-08 is in `docs/superpowers/specs/` and `plans/`; later
changes (dual accounts, notify, cell-click retry) have no spec.

## Accounts and sites

`src/config.py` defines `Site` (staff `starspossfbns`, student
`starspossfbstud` — same host, different J2EE context root, identical endpoint
suffixes) and `Account` (site + credential env-var names + a
`slot_priority(target_date)` rule). `ACCOUNTS = (STAFF_ACCOUNT,
STUDENT_ACCOUNT)`. An account whose rule returns `()` sits
the run out. Each `PolyUHttpClient` is bound to one `Site` and derives its
URLs and Referer headers from it — never hardcode a context root in the
client.

- **Staff** (`POLYU_USERNAME`/`POLYU_PASSWORD`): weekends only since
  2026-10-08, rule `slot_priority_for`.
- **Student** (`POLYU_STUDENT_USERNAME`/`POLYU_STUDENT_PASSWORD`): every
  day, rule `student_slot_priority_for`. Weekdays (since 2026-11-04) it tries
  `_STUDENT_WEEKDAY_SLOTS` — 18:30 → 17:30 → 19:30 → 20:30 → 21:30, both
  courts, so only losing all five is an exit 1. Weekends: the owner wants two
  consecutive hours, one per account, so the evening is split by parity: staff
  takes the **even** hours (18:30 → 20:30), student the **odd** hours (17:30 →
  19:30 → 21:30), both on both courts. Both fire at 08:30 blind to each
  other, so this static split is the only thing preventing overlap — never
  give either account a weekend fallback on the other's hours.
- **Student2 is gone.** The second student account (Wed/Fri targets) was
  removed on 2026-11-21 at the owner's request; only staff and student book.
  Its `POLYU_STUDENT2_*` secrets may still exist in the repo but nothing
  reads them — don't re-add the account without being asked.
- **Student result email.** Accounts with `notify_result=True` (only
  `student`) get their outcome emailed after every run they take part in —
  now every day. `src/notify.py` uses Gmail SMTP
  (`SMTP_USERNAME`/`SMTP_PASSWORD` = app password; recipient
  `NOTIFY_EMAIL_TO`, default `SMTP_USERNAME` — the repo is public, never
  hardcode the address). It runs strictly after `book_all`, is best-effort
  (failure is a WARNING), and must never change the exit code. A dry run
  sends a `[DRY RUN]` email — that is how to verify the SMTP secrets.
- **Per-account isolation.** A failed login or crash in one account is logged
  and the others still book; the run exits 1 afterwards. Each account logs
  through its own `build_logger(..., session_id=name)` so its password is
  redacted.

## Invariants (do not break these)

Timing:

- **Slots open at EXACTLY 08:30 HKT.** Never let a _submit_ go out earlier:
  no `skip_sleep=true` by default, don't remove the
  `asyncio.sleep(seconds_until_hkt_time(...))` calls in `booker.run` or the
  `wait_for_trigger` await in `book_via_http_outcome`, don't lower
  `TRIGGER_TIME_HKT`. Early sees no slots; late loses popular ones. The
  cell-click round is the one deliberate exception (next bullet).
- **A Cloudflare Worker triggers the workflow** (`infra/cloudflare-worker/`)
  at 07:30 HKT via `workflow_dispatch`; GH's scheduled cron proved
  unreliable, so book.yml has **no `schedule:` block** `[2026-05-10]`. The
  60-min lead absorbs runner queue delays. A second Worker cron at 08:35
  opens a GitHub issue (emails the owner) if the day has no successful run.
- **`skip_sleep` default MUST stay `false` in book.yml.** The Worker
  dispatches with no inputs, so defaults apply — `true` would book before
  slot-open and silently fail. The Worker also hardcodes `ref: "main"`.
- **Four-phase sleep — don't collapse it or skip the warmup.** 08:29:00
  login + bootstrap, close browser → 08:29:58 `client.warmup(n=candidates)`
  (one warm connection only helps the first concurrent POST) → 08:29:59.5
  cell-click every candidate (`PRECLICK_LEAD_SECONDS`) → 08:30:00.000 submit.
  A cold first POST at 08:30 once took 5.5s `[2026-06-05]`. The pre-click
  exists because a cell-click is one ~0.3s round trip from the US runner and
  only writes session state, not availability `[2026-09-19]`; from 2026-10
  submits queue 9–18s at PolyU, so arrival order is everything
  `[2026-10-15]`. If the pre-open click yields no ACCEPTED, the flow re-clicks
  at 08:30 (the old behaviour); a `pre-click: nothing ACCEPTED` WARNING means
  PolyU refused it — read the cell results before touching the lead time.
- **The trigger never waits for the pre-click round.** At 08:30:00.000 the
  flow submits whatever is ACCEPTED; clicks still in flight are dropped
  (`pre-click: N cell_click(s) still in flight` WARNING). A gathered round
  let 3 hung clicks hold every submit until 08:30:06+ `[2026-11-12]`. Only
  when nothing is ACCEPTED yet is the round awaited to its end.
- **Warmup never delays the trigger.** `booker.warm_all` waits only until
  the pre-click; stragglers keep running (not cancelled — they still add warm
  sockets) and the fire goes out on time, `max_connections=32` leaving room
  for cold connections. `max_keepalive_connections` must stay ≥ the largest
  candidate set (10), or httpx closes warmed sockets `[2026-11-12]`. Don't
  start the warmup earlier instead: PolyU drops idle keepalives after ~5s,
  so `WARMUP_LEAD_SECONDS` must stay small `[2026-09-20]`.

Hot path:

- **No search.** PolyU's Search takes ~4.5s server-side. `book_via_http`
  fabricates `AvailableSlot`s from the candidate set and posts straight to
  make_book.do; a nonexistent facility ID just returns OCCUPIED
  `[2026-06-03]`.
- **Cell-click results are per-candidate.** One OCCUPIED / TRANSIENT / FATAL
  never aborts its siblings.
- **Cell-click timeouts are retried, never final.** A round with no ACCEPTED
  but some ERROR_TRANSIENT re-fires just those candidates (`CELL_RETRY_*` in
  `http_booker.py`: rounds for up to 45s, 15s per request, paced ≥1s). No
  retry once anything is ACCEPTED — a ready submit must not wait on a slow
  sibling. A timeout says nothing about the slot `[2026-09-20]`.
- **A cell-click 403 is re-clicked after a CSRFToken refresh**, at most
  `CELL_403_REFRESH_MAX` times, only while nothing is ACCEPTED; any other
  cell-click ERROR_FATAL stays final `[2026-11-14]`.
- **Submits: concurrent within a group, groups staggered, never serial**
  (`SUBMIT_STAGGER_SECONDS = 2.5`: group N+1 launches when earlier groups
  settle or the stagger elapses). Serial submits let one hung rank-0 lock out
  its siblings `[2026-06-18]`; serial groups lost 7 runs `[2026-08-19]`.
- **The winner is chosen by rank, never by arrival order** — groups overlap,
  so a fast 19:30 answer must not beat a slower 18:30 one. Launching stops
  early once any submit has answered SUCCESS (don't burn the daily quota on a
  fallback) or a settled group holds a FATAL (auth dead, or — since 2026-10 —
  the booking went through behind an error page; the records decide). A
  group is "settled" when its **first** submits have all answered: one that is
  busy retrying must never hold back the next group's launch. A submit 403 is
  `ERROR_FORBIDDEN`, not FATAL, and never stops the ladder.
- **A submit answered 403 / 5xx / transport error is re-clicked and
  re-submitted** (403: after a CSRFToken refresh), per candidate, at most
  `SUBMIT_RETRY_MAX` times inside `SUBMIT_RETRY_WINDOW_SECONDS`; it stops once
  any submit of the account is SUCCESS or FATAL. First submits are untouched —
  never move the retry ahead of them `[2026-11-21]`.
- **Two timeout budgets** (`PolyUHttpClient(timeout=6.0,
submit_timeout=45.0)`). `timeout` guards cell_click/warmup: 150–300ms warm,
  and gathered, so one hang stalls the whole submit phase (retry rounds get
  15s — nothing is queued behind them). `submit_timeout` guards
  make_book_submit.do, which legitimately takes 4–6s+ at 08:30 (9–18s+
  since 2026-10); connect stays on the short budget. Aborting a submit
  usually rolls it back server-side (not always: 10-12 booked through a
  ReadTimeout), so waiting always beats giving up `[2026-08-19]`
  `[2026-10-15]` `[2026-10-16]`.
- **Double-booking is prevented by PolyU's quota, not by us** (one booking
  per day; a surplus commit gets the quota page `[2026-08-29]`). The
  multi-SUCCESS WARNING stays as belt-and-braces. Deliberately no auto-cancel
  path.
- **Submit result is classified from one response — no waiter race.**
  Location `make_book_result.do` ⇒ SUCCESS; "occupied" (case-insensitive)
  in the body or any `make_book*` redirect ⇒ OCCUPIED `[2026-06-07]`;
  403 ⇒ `ERROR_FORBIDDEN` (submit only);
  anything else ⇒ `ERROR_*`. Every `ERROR_*` from `cell_click`/`submit` logs status +
  Location + body_len + preview + markers + context, with `preview`/`context`
  built from the page's **visible text** (`_visible_text`, `_diag_context`),
  never raw HTML — PolyU error pages are ~30 KB of chrome around one line
  `[2026-09-06]`.
- **The outcome is confirmed against PolyU's booking records, never from
  the submit response alone.** After the submit phase (and in a dry run),
  `_recorded_booking` GETs the "Cancel Booking" page
  (`Site.cancel_book_url`, parsed by `parse_booking_records`) and any tennis
  booking on the target date counts as booked — exit 0, result email
  "订到" with a `备注` line. Since PolyU queues submits, a booking that went
  through has answered with a ReadTimeout and with the 42689-byte "Failed to
  reserve facility" page (ERROR_FATAL), and the owner was emailed "未订到"
  for four booked courts `[2026-10-16]`. A SUCCESS response is still trusted
  on its own (a records mismatch only warns); an unreachable records page
  keeps the submit verdict. Keep this off the hot path — it runs only once
  every launched group has settled.

Hygiene:

- **Password redaction.** All logging goes through `src/log.py:build_logger`
  (the filter replaces the password with `***` before any handler) — no
  `print()`, no root logger. Playwright errors can quote field values.
- **Login verification.** After submitting credentials, `login()` raises
  `LoginFailed` if the URL still contains `loginhome` or the username field
  is still present — wrong credentials must not masquerade as a downstream
  selector timeout.
- **Exit codes drive notification.** Exit 0 = every active account booked
  (silent). Exit 1 = any account got no slot or errored — GitHub emails the
  workflow owner. Staff deliberately has no success notification; the
  `student` result email is separate and never feeds the exit code.
- **Tests are offline.** Everything in `tests/` uses fakes (e.g.
  `_FakeClient`) — no network, no Playwright. Don't add live integration
  tests; verify with `--dry-run` against the real site.
- **The runner image is pinned** (`runs-on: ubuntu-24.04`, not
  `ubuntu-latest`): the label's move to 26.04 broke `playwright install` and
  cost three days `[2026-11-12]`. Bump it only after a dry run on a branch.
- **CI sets `TZ: Asia/Hong_Kong`** — `dates.py:now_hkt()` assumes it. Don't
  remove it from `.github/workflows/book.yml`.

## Reading a failed run

Check latencies before suspecting the code:

- **Every candidate OCCUPIED within ~0.5s of 08:30** → the courts were
  reserved ahead of the public release; nothing to fix. A slot lost to
  competition answers after normal submit latency (~3.8–6s in 2026-09,
  ~9–18s since 2026-10 `[2026-10-15]`). Cell-click
  ACCEPTED is only session state, not availability `[2026-09-19]`.
- **`submit unexpected … ERROR_FATAL` next to a SUCCESS** → PolyU's quota page
  rejecting the surplus commits; expected on every healthy day, because 18:30
  answers at ~3.8s, after the stagger has already launched 19:30. The quota
  check counts a sibling commit still in flight, so the rejection can arrive
  _before_ the SUCCESS `[2026-09-17]`.
- **`cell_click transport error: ReadTimeout` + `retrying them (attempt N)`**
  → PolyU was slow; the retry path is working as designed `[2026-09-20]`.
- **`no SUCCESS response … but PolyU's records show … counting it as
  booked`** → the court is booked; the submit answered with an error page or
  a timeout. The 42689-byte (student) ERROR_FATAL page says "Failed to
  reserve facility" and has meant a _successful_ booking every time it was
  checked (10-14, 10-15, 10-16) `[2026-10-16]`; the 42726-byte OCCUPIED page
  (37 bytes longer) is a real loss (10-13). The staff twin (29640 vs 29677)
  is presumably the same pair, unconfirmed.
- **`cell_click(s) answered 403; CSRFToken refresh N/3: token changed /
  unchanged`** → the 403 path; whether the token changed and whether the
  re-click landed is the evidence the open question below needs
  `[2026-11-14]`.
- **`submit … answered ERROR_FORBIDDEN / ERROR_TRANSIENT; retry N/2`** → the
  submit retry; the `submit retry rank=…: cell=…` line and the final
  `submit rank=…` line say whether it landed `[2026-11-21]`.
- **500 "We'll be back soon!" (1992 bytes)** → PolyU's backend fell over;
  expect 403s and cell-click timeouts in the same run `[2026-11-21]`.
- **`Payment exceeds Balance Amount`** (42692 bytes, ERROR_FATAL) → the
  account's balance is below the $15 fee; top it up, nothing to fix
  `[2026-11-21]`.
- **Open:** a 403 "There is a problem" page (6174 bytes student, 6120 staff)
  — on submits since 10-09, on every cell_click on 11-14; cause unknown. It
  comes with PolyU overload, and on 11-17 the token had changed server-side
  (a session rebuilt after a failover?) `[2026-11-21]`.
  Every `unexpected`/`occupied` line logs `message=` (text after the last
  "Make Booking"); read it before assuming what a page means `[2026-09-17]`
  `[2026-10-15]`.

## Maintenance hooks (when PolyU changes)

- **Selectors are externalized** in `src/config.py:Selectors`. Symptom:
  `Selector ... is not configured` or a Playwright timeout on a specific
  element. Fix: re-run `scripts/discover_selectors.py` (needs
  POLYU_USERNAME/POLYU_PASSWORD), inspect `artifacts/*.html`, update the
  dataclass. `require()` raises on any `PENDING_DISCOVERY` sentinel.
- **HTTP request shapes are externalized** via `scripts/capture_http.py`,
  which runs the flow under Playwright with request/response hooks and dumps
  `artifacts/http_trace.json` (credentials redacted). Symptom:
  `PolyUHttpClient` 4xxs or unexpected response shape. Fix: re-capture and
  update the templates in `src/http_client.py`. Requires a known free
  off-peak slot — see the script's header comment. CI uploads any
  `artifacts/` content if present; the booker itself creates no files.
- **Dry-run does not prove PolyU still accepts our cell-click POST shape.**
  To live-test that: drop `dry_run`, point an account's slot rule at a
  known-free off-peak window, and run before 08:30 HKT.

## Tuning knobs

- Slot preferences: per-account rules in `src/config.py` (tuples of
  `(start, end)`, tried in order): `_STUDENT_WEEKDAY_SLOTS`,
  `_STUDENT_WEEKEND_SLOTS`, `_STAFF_WEEKEND_SLOTS`. Extra rungs are cheap
  insurance on contested evenings `[2026-09-16]`.
- Trigger time: `TRIGGER_TIME_HKT` in `src/config.py`.
- Days-ahead window: `DAYS_AHEAD` in `src/dates.py`.
- Submit stagger / retries: `SUBMIT_STAGGER_SECONDS`, `SUBMIT_RETRY_*`, `CELL_RETRY_*`
  in `src/http_booker.py`.

## Weekday-specific adjustments

Each account's rule in `src/config.py` decides which target weekdays it books.
When every account's rule returns `()`, `run()` short-circuits with exit 0
(no sleep, no Playwright launch) — the watchdog treats the day as accounted
for and does not open an issue; no day currently hits that path. The
per-weekday schedule is in "Accounts and sites" above.

`BOOKING_PAUSED` (`src/config.py`) is the master switch above all of that:
while `True`, `run()` returns 0 before looking at any rule (dry runs
excepted). Use it for closures (exams, maintenance) instead of emptying the
slot rules or disabling the workflow — a disabled workflow makes the watchdog
open an issue every morning.
