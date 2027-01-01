# Put the public demo online (free)

The public demo is a folder of static files: no backend, no database, no key. You do every step here yourself, in the browser. It needs no payment. **If a page asks for an API key or a card, stop: you are in the wrong place.**

The button names come from Cloudflare's documentation, read on 2027-01-02. They may look a little different.

## 1. Push and wait for CI

```bash
git push
```

Open the repo on GitHub, tab **Actions**, and wait for the green mark. Cloudflare does **not** wait for CI: once it is connected, every push to `main` goes online when its build works. So run `make web-check` before you push a change of the page.

## 2. Create a Cloudflare account

1. Open <https://dash.cloudflare.com/sign-up> and sign up with your email address and a new password.
2. Confirm the email that Cloudflare sends you.
3. Turn on two-factor login in your profile: whoever gets into this account can change your page.
4. If Cloudflare asks you to add a domain, skip it. You get a free address that ends in `.pages.dev`.

## 3. Connect the repo

1. In the menu, open **Workers & Pages**, then **Create application**.
2. The first choice you see is for Workers. **Do not use it.** At the bottom, take the link to Cloudflare Pages (**Get started** or **Continue to Pages**).
3. Choose **Import an existing Git repository**, then **GitHub**, and log in.
4. GitHub asks which repos Cloudflare may see. Choose **Only select repositories** and pick `ntsb-report-qa`. Cloudflare needs no other repo.
5. Select the repo, then **Begin setup**.

## 4. Build settings

| Field | Value |
|---|---|
| Project name | `ntsb-report-qa` (it becomes the address, if it is still free) |
| Production branch | `main` |
| Framework preset | None |
| Build command | `npm run build:recorded` |
| Build output directory | `out` |
| Root directory (advanced) > Path | `frontend` |
| Environment variables | none |

Select **Save and Deploy**. In the build log, look for Node `24.4.1`, which comes from `frontend/.nvmrc`. If the log shows another version, add the environment variable `NODE_VERSION` with the value `24.4.1` and build again.

If the build stops with "NEXT_PUBLIC_API_URL must be an address", the build command is `npm run build`. It must be `npm run build:recorded`.

## 5. Two settings afterwards

In the project, under **Settings**:

- **Preview branches: None.** Otherwise other branches get a public address too.
- **Build > Build watch paths, include paths: `frontend/*`.** Then a change of the backend or the docs does not build the page again.

## 6. Check the live page

1. Open the address. You see "Live questions are off in this public demo" and no question field.
2. Open all three examples, then "How it works", then reload that page.
3. Follow "How to run it locally". It must open the README at that section.
4. Open the browser's developer tools (F12), tab **Network**, and reload. Every line must go to your `.pages.dev` address.
5. Open the page on your phone.

Send me the address (it is public, not a secret), and I check the same things.

## If something goes wrong

- **Go back to the version before:** project, **Deployments**, the three-dot menu of an older one, **Rollback to this deployment**.
- **Take the page offline:** project, **Settings**, **Delete project**. The repo is not touched.
