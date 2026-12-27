# Build log

One entry for each phase of `AGENTS.md`, section 15: what was run, what came out, and what could not be run. The build machine was Linux on x86 with Node 26.15.1, Python 3.14.11 and Docker 29.10.2, without a Mac, a browser, or any API key.

## Phase 0: skeleton

- Ran from an unzipped copy: `make migrate` twice, `make dev`, Ctrl+C in a real terminal, `make lint types test`, `make test-int`, `make client` (no change), and all four image builds. The page's own scripts, run in jsdom, showed the API's answer.
- `make setup` stopped at its last step there, because the machine blocks Playwright's Chromium download.
- Not run: anything on macOS, the GitHub workflow, `uv audit` (its server was blocked).

## Phase 1: reading, operations and checks

- 339 backend tests passed. `core/` line coverage: 99%.
- Every operation has normal, blank and bad-value tests. Hypothesis found no operation, format or check that raises on random text.
- Section 6 limits are tested at the limit and one past it.
- Spec changes: header search (section 6) and the text encoding warning. See "Spec changes" at the end.

## Phase 2: evaluation and the name-matching baseline

- 359 backend tests passed. Generating both splits again gives byte-identical files. The right answers score perfectly against themselves, and ten planted mistakes are each caught.
- Baseline on the 20 dev cases: 5.76% silent errors, 78.95% value accuracy, 46.67% rows ready. Its header words were tuned on dev only.
- Nothing was run on the 30 test cases beyond checking that their files are reproducible.
- Waiting for the owner: the 10 handmade cases in `evals/handmade/`.

## Phase 3: database, API and jobs

- 504 unit tests and 29 integration tests passed, the second group against a real PostgreSQL 18.7.
- Tested: load twice adds nothing; another workspace gets 404 on every route; all 144 pairs of status moves; expired files, rows, questions and saved agent state are gone; both upload limits; retries, the last failure, and a job whose worker died.
- Parts of phase 4 were written before these checks passed, because the jobs call the agent. The agent's own checks came after.

## Phase 4: the agent

- 615 unit tests and 42 integration tests passed. `make eval-check` passed without a key.
- Tested: an import goes on after the app and the worker restart between question and answer; a second file with the same columns makes no model call and asks nothing; planted instructions change no clean value; refusals, broken replies and spent budgets end in a person's choice; the daily limit holds when calls race.
- Mistakes the tests found, now fixed: an answer of the wrong shape crashed the API; a saved mapping crashed on a file whose headers had other capitals.
- Not run: any call to Claude. There are no recorded replies yet, so `make eval` scores name matching only, and says so. `make eval-live` records them. It needs your key, names the most it can cost and asks first.
- How well the real model ignores planted instructions is therefore not measured. What it can do if it obeys them is tested: a reply can only be a mapping of this file's columns, and anything else is refused.
- Evaluations run without generated code, so they give the same result on any machine.

## Phase 5: sandbox and model choice

- 616 unit tests and 65 integration tests passed, 23 of them with real sandbox containers.
- Hostile code tested in the box, with the quick filter switched off: no network, nothing written, no secrets or host files, endless loops, sleeps, a memory bomb, a fork bomb, endless output and forged output. Each was stopped, and no container was left behind.
- A mistake the tests found, now fixed: a box that printed without end could not be stopped, because Docker keeps a dead container open until its output is read. The runner now reads on while it stops the box.
- Added to the spec's Docker flags: `--ipc none`, because `/dev/shm` stays writable in a read-only container without it, and `--pull never`, so a missing image is never replaced by one from the internet.
- Not run: gVisor (`runsc`). All of this ran on `runc`. `SANDBOX_RUNTIME=runsc make test-int` repeats the tests on the server.
- Not run: the comparison of the three models, which costs money and needs your key. `make eval-live MODEL=...` runs one model and `make compare` prints them side by side. So the model is not chosen yet, and whether Rowbridge beats the baselines is not known.

## Phase 6: web app

- 617 unit tests, 25 web tests and 66 integration tests passed. The backend, web and runner images built.
- The section 18 demo was walked on the running app with the pages' real scripts in jsdom: sample, question, mapping, load twice (59 new, then 59 already there), next month's file with no question, the workbook, and results. The accessibility scan (axe) found nothing on six states. Text contrast was calculated from the colours: at least 4.8 to 1, light and dark.
- Not run: Playwright. This machine could not download Chromium. The five browser tests in `web/e2e` are written, but no one has run them, so layout, phone width and real keyboard use are not proven. `make e2e` runs them.
- Added to the API: `PUT /mappings` also takes `{"target", "column"}`, so a person picks a column and the server picks how to read it. Row errors come in words.
- The backend image is now built from the repository root, because the demo files and the published results are part of the app.
- radix-ui 1.9.1 was used while building, because 1.10.0 was less than a day old and pnpm refuses such new packages.

## Phase 7: HubSpot

- 633 unit tests, 26 web tests and 68 integration tests passed. HubSpot's part ran against a stand-in that follows HubSpot's pages for API version 2026-09, read before writing it.
- Tested: success, 207 with one refused contact, 429 with and without `Retry-After`, 423, 503, no connection, a refused key, loading twice, a kept lifecycle stage, and the setup and reset scripts with a yes and with a no.
- Not run: any call to HubSpot. Loading a sample twice into a test account needs your account and your yes.
- HubSpot's pages list per-contact error answers for creating contacts, not for upserting. So the connector takes both kinds of answer: errors for single contacts, and a refusal of the whole batch, which it then splits to find the bad contact.
- A blank stage is left out instead of sent, because sending it would erase the stage HubSpot has. Other blank cells are sent, as the build file asks.
- One test failed once when a run crossed a full minute, because the clean-up job that runs every minute did the test's work first. Tests now run without the clock's jobs.

## Phase 8: public launch

- All tests of the earlier phases still pass, plus four for counting visitors' addresses.
- The whole production setup ran on this machine over HTTPS with Caddy's own test certificate: `deploy.sh`, all seven containers, the demo on the production build, and generated code from the worker to a sandbox box.
- Tested there: the api and web cannot reach the runner, the runner reaches nothing but Docker, only Caddy and the worker have a way out, the api holds no Claude or HubSpot key, an import survives a restart between question and answer, forged addresses do not lift the daily limit, and requests over 3 MB are refused.
- A broken version was deployed twice, once with a changed database and once with a crashing API. Both times the server went back to the version before.
- Mistakes this found, now fixed: too little memory for the migrate step, an address clash that kept Caddy from starting, and a clean-up in `deploy.sh` that could have removed the sandbox image.
- Not run: anything on AWS or GitHub. `bootstrap.sh` was only checked for syntax, `deploy.yml` and `health.yml` have never run, and `send_deploy.sh` ran against a stand-in for AWS's command line. gVisor could not be tested here, so this copy used `runc`.
- Not done, and yours: the server, the domain, the first deployment, and the checks in `infra/LAUNCH.md`.

## Phase 9: hardening and handover

- 642 unit tests, 26 web tests and 68 integration tests passed, 23 of them with real sandbox containers. Lint, types, the production build of the web app and `make eval-check` passed.
- The whole code was read once more against `AGENTS.md`, section by section. Found and fixed: a 5 KB workbook with one cell very far away made the reader need gigabytes and killed a container of 512 MB. Such files are now refused before they are opened. Model calls and sandbox runs got their own trace spans.
- Not run: the 30 test cases. They are for one final run with the chosen model. The results on the site and in the README hold name matching only, on dev cases, and say that the rest has not been run.
- Not done, and yours: the 60-second recording, the live link, and the 10 handmade cases.

## Spec changes

What was built differently from `AGENTS.md` as first written, and why. Everything else follows it.

1. **Section 3, SQLAlchemy:** installed as `sqlalchemy[asyncio]`. Version 2.1 no longer installs greenlet by itself, and its async part needs it.
2. **Section 3, radix-ui:** 1.9.1 instead of 1.10.0, which was less than a day old. pnpm refuses packages that new. `cd web && pnpm add --save-exact radix-ui@1.10.0` changes it.
3. **Section 10, health checks:** `/healthz` and `/readyz` are under `/api/v1`, because Caddy sends only that path to the API.
4. **Section 6, header search:** a row that holds an email address or a date is never taken for the header. Otherwise a blank header cell made the first contact the header.
5. **Section 6, text encoding:** UTF-8 is tried first, Windows-1252 is preferred when it is close, and a guessed encoding shows a warning.
6. **Section 6, limits:** a workbook whose used cells span more than 500,000 places is refused, because the reader makes room for the empty ones too.
7. **Section 8, Docker flags:** also `--ipc none`, which closes the one writable place left, and `--pull never`.
8. **Section 10, `PUT /mappings`:** also takes `{"target", "column"}`, so a person picks a column and the server picks how to read it.
9. **Section 11, HubSpot:** a blank lifecycle stage is not sent, because it would erase the one HubSpot has. A batch refused as a whole is split to find the bad contact.
10. **Section 14, evaluation:** runs with generated code off, so it gives the same result on any machine.
11. **Section 17, server:** `.env` also holds `IMAGE_REPOSITORY` and `DOCKER_GID`. The api and web containers have no way out to the internet. An IPv6 network of size /64 counts as one visitor address. The GitHub image packages have to be public. `infra/send_deploy.sh` and `infra/LAUNCH.md` were added.
12. **Sections 3, 7 and 12, Gemini:** added on 27 December 2026 because the owner has a free Gemini key. A `MAPPER_MODEL` that starts with `gemini-` uses `GeminiMapper` and `GEMINI_API_KEY`. It needs no new package. Because there is no SDK, it tries again itself when Google answers 429 or 5xx, four tries at most. Claude stays the default. Prices come from Google's price page of that day.

## After phase 9: check on a Mac, 27 December 2026

- Ran on macOS with Docker Desktop, in a copy of this folder: lint, types, 642 unit tests, 27 web tests, 68 integration tests, `make eval-check`, the client check, both audits, and for the first time the five Playwright tests. All pass after the fixes below.
- `.env.example`, `.gitignore` and `.github/workflows/` were missing from this folder, so `make setup` and two unit tests failed. `.env.example` is section 12 word for word. The others were written again from sections 16 and 17. actionlint accepts the workflows, but they have never run on GitHub.
- Fixed: the import page was 1,600 pixels wide on a phone; a page that was still loading said "Sent 0"; the file picker did not offer `.tsv` files; after a bad AI reply, the notice blamed the budget; a job whose worker died could wait longer when the database's clock was behind.
- The sandbox's network test now checks that only loopback is switched on and that there are no routes. Docker on a Mac also lists tunnels that are switched off, and the test took those for a network.
- Open, for the owner to decide: section 7 wants a second try after a reply that does not parse. Its cost is unknown, so the most it can be is counted, about $0.37 with Claude Opus 5.6. A second try then does not fit in `IMPORT_LLM_BUDGET_USD=0.50` (section 12) and never happens.

## Gemini and the owner's keys, 27 December 2026

- One generated dev case (01) went through the running app with `gemini-3.5-flash-lite`: no questions, all 440 expected values in ready rows right, one model call of 4.5 seconds. Loading it twice left 44 contacts for 44 emails. A second upload reused the recipe and made no model call. One file says nothing about the error rate; the recorded comparison is still to be done.
- `gemini-3.8-flash` never answered within the time limit that day, not even a one-line prompt. `gemini-3.5-flash-lite` answered 503 twice.
- Google does not enforce the `const` keyword, so the first reply used invented operation names. The schema is now sent with `enum`.
- `make e2e` sets `LLM_MODE=fake` when it starts the app, so a live `.env` no longer makes the browser tests call a model.
- 655 unit, 27 web, 68 integration and 5 Playwright tests, lint, types and `make eval-check` pass.
- HubSpot, in a developer test account and with the owner's yes: `make hubspot-setup` added the three properties, and found them there the second time. `messy_crm.csv` was loaded twice: 59 created, then 59 updated, none refused. Reading them back from HubSpot gave 59 contacts and all 531 values as sent. Without the owner's token the load was refused. `make hubspot-reset` was not run. Refused rows, 429 and 5xx answers are tested with mocks only.

## Groq, 27 December 2026

- Added at the owner's request, as `GroqMapper`, for `openai/gpt-oss-120b` and `openai/gpt-oss-20b` (`GROQ_API_KEY`). Like Gemini, it departs from sections 3, 7 and 12 and needs no new package. Both now wait as long as the provider asks after a 429, up to a minute.
- The same dev case (01) went through the running app four times. `gpt-oss-120b` asked two, three and one questions, and `gpt-oss-20b` asked one. None was needed according to `meta.json`, and Gemini had asked none. The one import that was finished, with 120b, had all 440 values right, loaded twice, and was then reused without a model call.
- A free key allows 8,000 tokens a minute. A second import right after the first waited, and its call took 38 seconds.
- 664 unit tests, the 45 integration tests without the sandbox, lint, types and `make eval-check` pass. The web and sandbox code did not change, so their tests were not run again.

## Model choice, 27 December 2026

- The owner asked for Groq with a free key, no public launch, and for the rest to be finished without further questions. So the models compared in phase 5 are Groq's two, not Claude's three, and phase 8 is left out. The deployment files stay, and have never run on a real server.
- Dev cases, 20 files:

| Model | Silent errors | Value accuracy | Questions a file | Cost a file | Seconds a file |
| --- | --- | --- | --- | --- | --- |
| `gpt-oss-120b` | 0.40% | 98.87% | 2.5 | $0.0026 | 3.4 |
| `gpt-oss-20b` | 2.38% | 96.08% | 2.9 | $0.0019 | 3.1 |

- `gpt-oss-120b` is the default now. It beats name matching (5.76%) and its own single prompt (3.43%). Costs are at Groq's paid prices; the free key was billed nothing. Times leave out the waits for the free limit.
- Only a third of its questions were truly needed. That was not tuned, because the prompt was frozen to keep the daily allowance for the final run.
- Section 14 wants the 10 handmade cases from the user. The owner passed them on, so they were typed from invented examples, before any system had run on them.
- Found by the live runs and fixed: the runner used a new event loop for each file, which broke the client's connections; Groq's answer 400 for broken JSON counted as an outage; so did 413, for a request over the free limit.
- The browser tests start 5 to 7 imports, and one address may start 20 a day. After three runs on one day they need `IMPORTS_PER_DAY_PER_IP=200 make e2e`.
- `web/e2e/record-demo.mts` plays the demo of section 18 and saves its pictures, which became `docs/demo.gif`.
- **The final run of phase 9 is not finished.** Groq's daily limit stopped it after 8 of the 10 handmade files, and none of the 30 test files was started. The owner chose to stop there. The answers so far are in `evals/recordings/`, nothing was scored, and nobody looked at how they did. The README has the commands to finish it. The published numbers are for the dev cases.
