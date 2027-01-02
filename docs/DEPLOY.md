# Put the public demo online (free)

**Live since 2027-01-02:** <https://ntsb-report-qa.lumorafluxstudio.workers.dev>

The public demo is a folder of static files: no backend, no database, no key. You do every step here yourself, in the browser. It needs no payment. **If a page asks for an API key or a card, stop: you are in the wrong place.**

The button names come from Cloudflare's documentation, read on 2027-01-02. They may look a little different.

The demo runs as a **Cloudflare Worker with static files only**. "Worker" is Cloudflare's name for a project. Ours has no program in it, only the files of the page. [frontend/wrangler.jsonc](../frontend/wrangler.jsonc) tells Cloudflare which folder to publish. Wrangler is Cloudflare's upload tool.

**Every push to `main` that builds goes online.** Cloudflare does not wait for CI, so run `make web-check` before you push a change of the page.

## 1. Account and project

If you already have the project, go to part 2.

1. Sign up at <https://dash.cloudflare.com/sign-up>, confirm the email, and turn on two-factor login in your profile.
2. Open **Workers & Pages**, then **Create application**, and import the GitHub repo.
3. When GitHub asks which repos Cloudflare may see, choose **Only select repositories** and pick `ntsb-report-qa`.
4. The project name must be `ntsb-report-qa`, the same as `name` in `wrangler.jsonc`.

## 2. Build settings

Open **Workers & Pages**, your project, **Settings**, **Build**. Change these fields to exactly this, and save:

| Field | Type this |
|---|---|
| Production branch (under Branch control) | `main` |
| Root directory | `frontend` |
| Build command | `npm run build:recorded` |
| Deploy command | `npx wrangler@4.177.0 deploy` |
| Enable Preview Builds (under Branch control) | off |
| Build watch paths, include | `frontend/*` |
| Build variables and secrets | none |
| API token | leave what Cloudflare made. Do not copy it anywhere |

- **Root directory** is the important one. Without it, Cloudflare looks in the top folder, where there is no page.
- **The version in the deploy command** keeps every build the same. Without it, each build takes the newest Wrangler.
- **No install command:** Cloudflare installs the packages by itself before the build command. Our `.npmrc` makes sure that no package runs code during that.
- **Another page, "Variables and Secrets",** is for programs. Ours has none, so leave it empty.

## 3. Push, and watch the build

```bash
git push
```

The push starts a build. Open the project, **Deployments**, **View Build History**, and the newest build. A good log shows, in this order:

1. Node `24.4.1`
2. the install, then `next build`
3. `Read ... files from the assets directory`, then the address of the page

Also wait for the green mark of CI on GitHub (tab **Actions**). If you changed a setting after the push, use the menu next to the build and **Retry build**.

The address looks like `https://ntsb-report-qa.YOUR-SUBDOMAIN.workers.dev`. The middle part belongs to your account and is public.

## 4. Check the live page

1. Open the address. You see "Live questions are off in this public demo" and no question field.
2. Open all three examples, then "How it works", then reload that page.
3. Add `/nope` to the address. You see a "not found" page.
4. Follow "How to run it locally". It must open the README at that section.
5. Open the browser's developer tools (F12), tab **Network**, and reload. Every line must go to your `.workers.dev` address.
6. Open the page on your phone.

Send me the address (it is public, not a secret), and I check the same things.

## If something goes wrong

| The log says | Do this |
|---|---|
| `EBADENGINE` or another Node version than `24.4.1` | Cloudflare did not read `frontend/.nvmrc`. Under **Build variables and secrets** add `NODE_VERSION` with the value `24.4.1`, save, retry |
| `Could not detect a directory containing static files` | The root directory is not `frontend` |
| `The directory specified by the "assets.directory" field ... does not exist` | The build command is missing |
| `NEXT_PUBLIC_API_URL must be an address` | The build command is `npm run build`. It must be `npm run build:recorded` |
| `The name in your Wrangler configuration file must match` | The project has another name. Tell me the name, and I change `wrangler.jsonc` |

- **Go back to the version before:** project, **Deployments**, the three-dot menu of an older one, **Rollback**.
- **Take the page offline:** delete the project in its **Settings**. The repo is not touched.

## Try it without an account

This builds the page and checks the upload, but uploads nothing and needs no login:

```bash
cd frontend
nvm use
npm ci --ignore-scripts && npm run build:recorded
npx wrangler@4.177.0 deploy --dry-run
```

`npx wrangler@4.177.0 dev` shows the page in Cloudflare's own runtime on your computer.

## Sources

- [Keys of the Wrangler file](https://developers.cloudflare.com/workers/wrangler/configuration/#assets): `directory`, `not_found_handling`, `html_handling`, and that `main` is optional when there are only static files
- [404 page](https://developers.cloudflare.com/workers/static-assets/routing/static-site-generation/) and [addresses with a slash at the end](https://developers.cloudflare.com/workers/static-assets/routing/advanced/html-handling/)
- [Build settings](https://developers.cloudflare.com/workers/ci-cd/builds/configuration/) and [Node version](https://developers.cloudflare.com/workers/ci-cd/builds/build-image/#overriding-default-versions)
- [Price](https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/): requests to static files are free. [Free builds](https://developers.cloudflare.com/workers/ci-cd/builds/limits-and-pricing/): 3,000 minutes per month
