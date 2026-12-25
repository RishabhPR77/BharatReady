# Hosting the website for free

One Docker image runs the pages, the API and the checks. It needs one Postgres database.

| Part | Where | Free allowance (checked 25 December 2026) |
|---|---|---|
| Website and checks | [Vercel Hobby](https://vercel.com/docs/plans/hobby), as a [container](https://vercel.com/docs/functions/runtimes/container) (beta) | 1 processor, 2 GB memory, 4 hours of processor time a month |
| Database | [Neon](https://neon.com/docs/introduction/plans) | 1 GB, 100 compute-hours a month |
| Sign-in | GitHub and Google | Free |
| Emails with codes | [Brevo](https://www.brevo.com/pricing/) | 300 a day |

**What free means here**

- **It starts when someone visits.** After 5 quiet minutes the next visit waits until the container has started.
- **A check goes on while its page is open.** Vercel stops every request after 5 minutes, so a check works in turns of 4 minutes. The page asks for the next turn, which goes on from the last finished page. A closed page means the check waits.
- **Checks stop after 3 hours of work in 30 days.** Vercel pauses *all* sites of an account that uses up its 4 hours, so BharatReady stops first. Pages and old reports still open.
- **Personal use only.** Vercel's free plan does not allow commercial sites.

## Steps

1. **Database.** Create a project on [Neon](https://neon.com), in Singapore to be close to the website. Copy its connection string.
2. **Website.** On [Vercel](https://vercel.com/new), import this repository. `Dockerfile.vercel` tells Vercel to build the container, and `vercel.json` puts it in Singapore. Before you deploy, add these environment variables:
   - `PORT`: `8000`
   - `DATABASE_URL`: the connection string
   - `BHARATREADY_SECRET`: at least 32 random characters
3. **Look at the address** Vercel gives you, such as `https://bharatready.vercel.app`. The example report already works there.
4. **Sign-in.** On GitHub, open **Settings → Developer settings → OAuth Apps → New OAuth App**.
   - Homepage URL: your address
   - Authorization callback URL: your address followed by `/auth/callback`
5. Create a client secret there. In Vercel, add `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`.
6. **Continue with Google.** In [Google Cloud](https://console.cloud.google.com/auth/overview), create a project and set up **Google Auth Platform** for external users. No card is needed.
   - Create a client of the type **Web application**, with your address followed by `/auth/google` as the authorized redirect URI.
   - Under **Audience**, publish the app. Until then, only test users can sign in.
   - In Vercel, add `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.
7. **Accounts with an email address.** On [Brevo](https://www.brevo.com), confirm a sender address and create an API key. In Vercel, set `BREVO_API_KEY` to the key and `MAIL_FROM` to the sender address. Vercel sends from changing addresses. The ones we have seen belong to its range `143.13.0.0/16`, so first try adding that under Security, Authorized IPs. If Brevo still refuses emails, its blocking of unknown IP addresses has to be turned off. If emails do not arrive, look for a line that starts with "Brevo refused an email" in Vercel's log.

Changed variables work after the next deployment: open **Deployments** and choose **Redeploy**.

Do not add a payment method to Vercel or Neon. Without one, they pause the service at the limit instead of charging you.

## Settings

| Variable | Meaning |
|---|---|
| `DATABASE_URL` | Postgres connection string |
| `BHARATREADY_SECRET` | At least 32 random characters, for sign-in cookies. Changing it signs everyone out and gives confirmed sites a new text |
| `BHARATREADY_BASE_URL` | The public address. Not needed on Vercel |
| `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | Sign-in with GitHub |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Continue with Google |
| `BREVO_API_KEY`, `MAIL_FROM` | Accounts with an email address. Without these and the GitHub or Google values, only the example is shown |
| `BHARATREADY_CONCURRENCY` | Pages open at once. Use 1 for each 512 MB of memory |
| `BHARATREADY_HOURS_PER_MONTH` | How long checks may work in 30 days, for all visitors together. 3 on Vercel, no limit elsewhere |
| `BHARATREADY_ALLOW_PRIVATE` | `host:port` values on a private network that may be checked, for development only |

## Backup and restore

Run these on your computer, with `DATABASE_URL` set to the same connection string:

```
uv run bharatready-web backup backup.zip
uv run bharatready-web restore backup.zip
```

Restore needs an empty database and restores everything or nothing. A backup holds private reports, email addresses and password hashes, so do not put it in the repository.

## Your own server

On any machine with Docker, put a proxy with HTTPS, such as Caddy, in front of port 8000. Then:

```
export BHARATREADY_BASE_URL=https://your-name.example BHARATREADY_SECRET=$(openssl rand -hex 32)
export POSTGRES_PASSWORD=$(openssl rand -hex 16)
docker compose up --build -d
```

Keep these values: the database only accepts the first password it was given.

## How it is protected

- **Private networks:** visitors choose which address the server opens. All browser traffic goes through a small proxy that looks up each name once, refuses anything that is not public, and connects to exactly that address. Redirects, images and WebSockets go through it too.
- **AI keys:** a visitor's key stays in memory until their check ends. It is never written to the database, a report or a log. If the server restarts, the check finishes without AI and says so. On Vercel, where the next request may reach another copy of the program, the key goes back to the visitor's own browser instead: encrypted, for one check and one hour, and out of reach for scripts.
- **Passwords** are stored as scrypt hashes. An account exists only after its owner typed the code from the email, in the same browser. A code works for 15 minutes and five tries. A new password ends all earlier sign-ins. Registering and "Forgot your password?" look the same whether or not an address has an account.
- **Text from checked sites** is escaped, and the page's security policy blocks scripts and styles inside it.
- **Reports are private** unless their owner shares them. Nothing asks for access to anyone's code.
- **Limits:** 10 checks a day for each person, 5 a day for a site nobody has confirmed, and 100 MB for each check.

**Known limit:** Chromium's own sandbox is off, because most free hosts do not allow it. The container is the protection instead, and the browser is started without the server's secrets. Do not run the website on a machine that holds other important things.
