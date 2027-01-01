# Frontend

The web page of NTSB Report Q&A: Next.js and TypeScript, built to plain static files. The browser calls the backend API directly; there is no Next.js server. The decisions are in [D-035](../DECISIONS.md).

## Run it

You need the Node version in `.nvmrc`. With [nvm](https://github.com/nvm-sh/nvm):

```bash
cd frontend
nvm install          # installs the pinned Node if you do not have it
nvm use
npm ci --ignore-scripts
npm run dev          # http://localhost:3000
```

The page needs the API on port 8000: run `make db-up` and `make run` in the repo root. Keep port 3000, because the API allows only that address by default.

## Try every state with the fake backend

The fake backend needs no database and calls no model. It is never part of the built page, and a test checks that. Its replies use the types of the real API.

```bash
npm run fake -- --wake=15    # terminal 1: sleeps 15 seconds first; without --wake it is awake at once
npm run dev:fake             # terminal 2: http://localhost:3000
```

Type one of these words as the question:

| Question | What the page shows |
|---|---|
| `good` (or anything else) | An answer with 2 statements and their quotes |
| `hostile` | HTML, a script and Markdown, all as plain text |
| `model_refused` | "I don't know" |
| `invalid_citation` | The answer could not be verified |
| `blocked_question`, `blocked_answer` | Blocked by a safety rule |
| `413`, `422` | What to change in the question, in our own words |
| `429 minute`, `429 day` | Your own limit, with a live countdown (42 seconds, 5 hours); "Ask" is off until it ends |
| `429 demo` | The limit that all visitors share: "5 hours" without seconds, and a link to the recorded examples |
| `503` | The model is not available |
| `timeout` | The page stops waiting after 60 seconds |

For "no connection", stop the fake backend while the page is open and ask again. For "waking up" that does not end, open the page without a backend; after 3 minutes it offers "Connect again".

## Recorded examples and numbers

`src/data/page-data.json` holds the recorded examples and every number of the "How it works" page. Do not edit it. In the repo root:

- `make page-data` writes it from the saved files in `eval/results/`. It stops when a shown quote is not in its source chunk.
- `make page-data-check` makes it again and compares. It also looks for the quotes in the local database.

## Checks

```bash
npm run lint
npm run typecheck
npm test
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run build   # writes out/
npm run test:build                                        # checks the files in out/
```

`make web-check` in the repo root runs all of them, and the tests below.

## End-to-end tests

They use the built page in a real browser (Chromium without a window), with the fake backend. Download the browser once, about 210 MB, outside the repo:

```bash
npx --no playwright install --only-shell chromium   # or: make web-browser
npm run e2e                                         # both modes: build, check the built files, run the tests
```

- The tests use their own ports, 3100 and 8101. They never reach the real backend on port 8000.
- Every test fails when the page calls any address except these two, and the browser cannot find other computers.
- `npm run e2e:live` and `npm run e2e:recorded` run one mode. In recorded mode there is no fake backend, and every request must be for an existing file of the site.
- `npm run e2e` leaves a test build in `out/`. Build again before you use `out/` for anything else; `make web-check` does that.
- Waiting times use a fake clock. The 60 seconds of a question are simulated too.

## The two settings

Neither is a secret: every visitor can see them. Both are read during the build.

- `NEXT_PUBLIC_API_URL` is the address of the API. `npm run dev` takes it from `.env.development`. A live build stops when it is missing or not valid.
- `NEXT_PUBLIC_LIVE=off` makes the public demo: **recorded mode**, with examples only. The page has no question form, calls no backend, and the code for it is not in the files. Not set means live.

```bash
npm run build:recorded                 # what the public host runs
NEXT_PUBLIC_LIVE=off npm run dev       # look at it on http://localhost:3000
```

How to put it online: [docs/DEPLOY.md](../docs/DEPLOY.md).

## API types

`src/api/schema.ts` is generated from the backend with `make api-types`. Do not edit it. A backend test fails when the file and the API differ.

## Direct dependencies

Only the first three are part of the page. The others run on the developer's computer and in CI.

| Package | Why |
|---|---|
| `next` | Builds the static page |
| `react` | The UI library that Next.js uses |
| `react-dom` | Connects React to the browser |
| `typescript` | Type checks. Version 5, not 7: `typescript-eslint` does not support 7 yet |
| `@types/node` | Types of Node.js, for the config and the tests |
| `@types/react` | Types of React |
| `@types/react-dom` | Types of React DOM |
| `tailwindcss` | Styles |
| `@tailwindcss/postcss` | Runs Tailwind inside the Next.js build |
| `eslint` | Lint rules, including the ban on raw HTML |
| `typescript-eslint` | Lets ESLint read TypeScript and use its types |
| `eslint-plugin-react-hooks` | Finds wrong use of React hooks, such as a missing effect dependency |
| `vitest` | Runs the tests |
| `jsdom` | A simulated browser page, so tests can show components. Version 29: newer ones need a newer Node |
| `@testing-library/react` | Shows a component in a test and finds its parts by label and role, like a screen reader |
| `@testing-library/dom` | Needed by the package above |
| `@testing-library/user-event` | Types, clicks and presses Tab like a person |
| `@playwright/test` | Runs the built page in a real browser for the end-to-end tests. It brings only its own 2 packages |

## Supply chain rules

- Exact versions only, and the lockfile is committed. The lockfile holds a hash of each download.
- `--ignore-scripts`: a package cannot run code while it is installed.
- When adding a package, take versions that are at least a week old: `npm install --save-exact --before=<date a week ago> <package>`. Hacked versions are often found within days. A security fix may be newer.
- Run `npm audit` after every change of dependencies. It is not a CI step, because a new report about an old package would then fail unrelated work.
