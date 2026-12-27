# Rowbridge

Rowbridge turns a messy contact spreadsheet into clean CRM records. It works out what each column holds, tests its own mapping, asks a person only about what is unclear, and loads the result without duplicates. The next file with the same columns needs no AI at all.

**Live demo:** none. The project runs on your own machine, with the steps below. `infra/` holds a deployment for one server that was tried locally and never on a real server.

![The demo in 60 seconds: one question, 59 clean contacts, loaded twice without doubles, and the test results](docs/demo.gif)

The recording uses the saved answers for the sample files, so no model was called in it.

## Results

The number that matters is the silent error rate: wrong values in rows marked ready, on fields where nobody was asked or warned.

<!-- results:start -->
20 dev cases, openai/gpt-oss-120b, 2026-12-27, commit `bf657b5`. Brackets hold 95% intervals.

| System | Silent error rate | Value accuracy | Rows ready | Questions a file |
| --- | --- | --- | --- | --- |
| Name matching, no AI | 5.76% [1.46%, 10.91%] | 78.95% [69.30%, 87.56%] | 46.67% [26.89%, 65.78%] | 0.0 |
| Single prompt | 3.43% [0.89%, 7.06%] | 94.52% [91.55%, 96.99%] | 74.66% [55.49%, 91.25%] | 0.0 |
| Rowbridge, questions left open | 0.26% [0.00%, 0.57%] | 83.97% [79.98%, 87.76%] | 84.92% [68.48%, 100.00%] | 2.1 |
| Rowbridge, questions answered | 0.40% [0.09%, 0.76%] | 98.87% [97.70%, 99.75%] | 93.18% [82.63%, 100.00%] | 2.5 |
<!-- results:end -->

**These are development results.** The final run, on 30 test files and 10 handmade ones that nothing was tuned on, is not finished, so there is no number for it. A free Groq key allows 200,000 tokens a day, which is too few to do it in one day. To finish it, run these two commands again each day until both print a table. Saved answers are not asked for again.

```bash
cd backend
PYTHONPATH=.. uv run python -m evals.run --live --final --split handmade
PYTHONPATH=.. uv run python -m evals.run --live --final --split test
```

Rowbridge runs with a script that answers its questions from the answer files, as a careful person would. A careless person would get worse results. Generated code was switched off. Every number comes from a file in `evals/results/`, and `make compare` shows the models side by side.

## Try it

1. Choose `messy_crm.csv`. Look at its mixed dates and joined names.
2. Answer the one question, about the order of day and month.
3. Read the mapping: source, change, reason, and values before and after.
4. Press **Load**, then **Load again**. Nothing is doubled.
5. Choose `messy_crm_next_month.csv`. It finishes with no question.
6. Open **Test results**, and see how often it is wrong and on which files.

## How it works

```mermaid
flowchart LR
  B[Browser] --> C[Caddy]
  C --> W[Next.js web]
  C --> A[FastAPI api]
  A --> P[(PostgreSQL)]
  K[Worker: LangGraph] --> P
  K --> M[Model on Groq]
  K --> R[Sandbox runner]
  R --> S[One-shot container, no network]
  K --> H[HubSpot]
```

The API stores an upload and queues a job in PostgreSQL. The worker describes each column in numbers and samples, and looks for a mapping that this visitor accepted before. If there is none, the model proposes one from that description. It never sees the whole file. Code then tries the mapping on up to 500 rows, lets the model repair what fails, and decides whether to ask. The import can wait days for an answer and survives a restart. At the end, plain code cleans every row.

## Five decisions, and what each cost

1. **Code decides when to ask, not the model.** A model that is wrong is often sure of itself. Rules look at evidence instead: a missing column, a date that fits two orders, a value without a meaning, too many failures. The cost is a few questions that a good model would not have needed.
2. **The model writes a mapping as data, not a program.** Ten fixed operations can be tested, shown to a person, saved, and used again for free. The cost is files that need something the operations cannot do. For those there is generated code, as the last resort, and a person has to approve it.
3. **A value that does not fit is an error, never a guess.** That keeps the silent error rate down. The cost is more rows for a person to fix.
4. **PostgreSQL does everything:** data, job queue, agent state, rate limits and budgets. There is one thing to run and back up, and a change and its job are saved together. The cost is less speed than a dedicated queue.
5. **Generated code runs in a new container each time.** It has no network, no writable disk and 15 seconds. The cost is about half a second for each run, and a runner that has to be guarded well, because it can reach Docker.

## Where it fails

- **Any table that is not a list of contacts.** There is one target format.
- **Names.** "Maria del Carmen Diaz" is split by rules, and rules do not know every culture.
- **Mixed currencies.** It keeps plain numbers or nothing. It does not convert.
- **Two people with one email address.** The first row wins, and the others are shown as duplicates.
- **Old text files with no sign of their encoding.** It guesses, and says that it guessed.
- **Careless answers.** It does what the person says.

## Questions people ask

**Why does code decide when to ask?** See the first decision. It also means that the rules can be tested without a model, and that a planted instruction cannot switch the questions off.

**Why is a mapping better than generated code?** A person can read it in seconds, it cannot do anything but its ten operations, and the second file reuses it with no model call.

**What stops a hostile file?**

- Size, rows, columns, unpacked size and the distance between cells are checked before the file is read in full.
- Text in cells is data. The model's reply can only be a mapping of columns that exist, so an instruction in a cell has nothing to take over.
- Generated code passes a quick filter, a person's approval and a locked container. The container is the real barrier, on gVisor in production.
- Cells that would run as formulas are made harmless in the CSV export.
- Uploads are limited for each visitor and address, and model calls stop at a daily budget.

**What changes at 1,000 times the volume?** Files move to object storage. Rows are cleaned in chunks by more workers and copied into the database in bulk. The queue and the rate limits move out of the main database, and old rows are dropped by partition. The mapping step stays the same, because it depends on the number of columns, not rows.

## Run it on a Mac

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and open it. In Settings > Resources, 3 GB of memory is enough. Then install the tools, once:

```bash
brew install git gh jq uv fnm
echo 'eval "$(fnm env --use-on-cd)"' >> ~/.zshrc && source ~/.zshrc
fnm install 26 && fnm default 26 && npm install -g pnpm@12.31.0
```

`uv` downloads Python 3.14 by itself. Then, in this folder:

```bash
make setup      # installs packages, builds the sandbox image, creates .env
make migrate    # starts PostgreSQL and prepares its tables
make dev        # starts everything. Ctrl+C stops it
```

Open http://localhost:3000. No key and no account are needed: without a model, the samples use saved mappings, and other files are matched by their column names. The app says so on each import.

| Runs on your machine | Address |
| --- | --- |
| Web app (Next.js) | http://localhost:3000 |
| API (FastAPI) and its docs | http://localhost:8000/api/v1/docs |
| Sandbox runner | http://localhost:8100/healthz |
| PostgreSQL 18, in Docker | localhost:5432 |
| Worker | No port |

`make dev` says so if another program already uses one of its ports. If port 5432 is taken, usually by a PostgreSQL you installed yourself, change the first 5432 in `compose.yaml` and the port in `DATABASE_URL` in `.env` to the same free port.

You can start five imports an hour. For more while you try things, raise `IMPORTS_PER_HOUR` and `IMPORTS_PER_DAY_PER_IP` in `.env`.

### With a real model

The default model is `openai/gpt-oss-120b` on [Groq](https://console.groq.com), and a free key is enough. Put it in `GROQ_API_KEY` in `.env` and set `LLM_MODE=live`.

A free key allows 8,000 tokens a minute, about one import, so a second one soon after waits. A file with very many columns does not fit at all, and its columns are then matched by name.

Two other providers work by changing `MAPPER_MODEL`:

- **Gemini:** `gemini-3.5-flash-lite`, with `GEMINI_API_KEY`. With a free Gemini key, Google may use what is sent to improve its products.
- **Claude:** `claude-opus-5-6`, with `ANTHROPIC_API_KEY`. It costs money, so set a low monthly limit in its console. It was not measured here.

With any of them, the app stops at `DAILY_LLM_BUDGET_USD`, counted at the paid prices.

```bash
make eval-live MODEL=openai/gpt-oss-20b # names the most it can cost, and asks first
make compare                            # the models side by side
make report                             # publishes the newest results, here and on the site
```

### With HubSpot

Use a developer test account. Put a service key in `HUBSPOT_SERVICE_KEY`, set `HUBSPOT_ENABLED=true`, and run `make hubspot-setup`. The owner's button on an import page asks for your `ADMIN_TOKEN`. `make hubspot-reset` archives what Rowbridge loaded, and nothing else.

## Checks

```bash
make lint types test    # no Docker needed
make test-int           # real PostgreSQL and real sandbox containers, in Docker
make e2e                # the demo in Chromium, with accessibility scans
make eval-check         # fails when results are worse than the saved baseline
make client             # rebuilds web/lib/api after the API changes
```

`make help` lists the rest. `BUILD_LOG.md` says what was tested in each phase, and what was not.

## Security and privacy

- Use invented data in the demo. Column names and up to 50 different values from each column go to the AI provider. Groq says that it does not keep them by default. Google may use what is sent with a free Gemini key, and Claude Opus 5.6 requires its provider to keep the data for 30 days.
- Files, rows and answers are deleted 24 hours after the upload, or at once with **Delete**. Contacts that a visitor loaded go after a week without a visit.
- A signed cookie ties each visitor to a workspace. Another visitor's import answers 404.
- Logs hold ids, counts and times. They never hold cell values, file names, keys or addresses.
- `.env` holds your settings and is never committed. In production, the app refuses to start with the `change-me` secrets.

## Credits

Built with FastAPI, LangGraph, Procrastinate, PostgreSQL, Next.js and gpt-oss on Groq. All sample contacts are invented with Faker. Phone numbers come from ranges reserved for fiction.
