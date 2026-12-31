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

## Checks

```bash
npm run lint
npm run typecheck
npm test
NEXT_PUBLIC_API_URL=http://localhost:8000 npm run build   # writes out/
npm run test:build                                        # checks the files in out/
```

`make web-check` in the repo root runs all of them.

## The only setting

`NEXT_PUBLIC_API_URL` is the address of the API. It is not a secret: every visitor can see it. `npm run dev` takes it from `.env.development`. A build stops when it is missing or not valid.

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

## Supply chain rules

- Exact versions only, and the lockfile is committed. The lockfile holds a hash of each download.
- `--ignore-scripts`: a package cannot run code while it is installed.
- When adding a package, take versions that are at least a week old: `npm install --save-exact --before=<date a week ago> <package>`. Hacked versions are often found within days. A security fix may be newer.
- Run `npm audit` after every change of dependencies. It is not a CI step, because a new report about an old package would then fail unrelated work.
