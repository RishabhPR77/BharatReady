# Hosting the website for free

One Docker image runs the pages, the API and the worker. It needs one Postgres database.

| Part | Where | Free allowance (checked 25 December 2026) |
|---|---|---|
| Website and worker | [Render](https://render.com/docs/free) | 0.1 CPU, 512 MB memory, 750 hours a month |
| Database | [Neon](https://neon.com/docs/introduction/plans) | 1 GB, 100 compute-hours a month |
| Sign-in | GitHub | Free |
| Emails with codes | [Brevo](https://www.brevo.com/pricing/) | 300 a day |

**What free means here**

- **Slow checks.** Three small pages in two languages took about a minute with 0.1 CPU. Large sites take much longer, and a very heavy page can run out of memory.
- **It sleeps** after 15 minutes without visitors, and the next visit waits about a minute. A check that was interrupted goes on after that.
- **If the memory runs out**, the server restarts and the check goes on from the last finished page. After three restarts it is given up.

With a card for the identity check, Oracle's free server is much faster. See [Your own server](#your-own-server).

## Steps

1. **Database.** Create a project on [Neon](https://neon.com), in Singapore to be close to the website. Copy its connection string.
2. **Website.** On [Render](https://dashboard.render.com/blueprints), choose **New Blueprint** and pick this repository. It reads `render.yaml`. Paste the connection string as `DATABASE_URL`. Leave the two GitHub values empty for now.
3. **Look at the address** Render gives you, such as `https://bharatready.onrender.com`. The example report already works there.
4. **Sign-in.** On GitHub, open **Settings → Developer settings → OAuth Apps → New OAuth App**.
   - Homepage URL: your address
   - Authorization callback URL: your address followed by `/auth/callback`
5. Create a client secret there. In Render, open **Environment** and fill in `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`.
6. **Accounts with an email address.** On [Brevo](https://www.brevo.com), confirm a sender address and create an API key. In Render, set `BREVO_API_KEY` to the key and `MAIL_FROM` to the sender address. If emails do not arrive, look for a line that starts with "Brevo refused an email" in Render's log.

Do not add a payment method to Render or Neon. Without one, they pause the service at the limit instead of charging you.

## Settings

| Variable | Meaning |
|---|---|
| `DATABASE_URL` | Postgres connection string |
| `BHARATREADY_SECRET` | At least 32 random characters, for sign-in cookies. Render makes one. Changing it signs everyone out and gives confirmed sites a new text |
| `BHARATREADY_BASE_URL` | The public address. Not needed on Render |
| `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | Sign-in with GitHub |
| `BREVO_API_KEY`, `MAIL_FROM` | Accounts with an email address. Without these and the GitHub values, only the example is shown |
| `BHARATREADY_CONCURRENCY` | Pages open at once. Use 1 for each 512 MB of memory |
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
- **AI keys:** a visitor's key stays in memory until their check ends. It is never written to the database, a report or a log. If the server restarts, the check finishes without AI and says so.
- **Passwords** are stored as scrypt hashes. An account exists only after its owner typed the code from the email, in the same browser. A code works for 15 minutes and five tries. A new password ends all earlier sign-ins. Registering and "Forgot your password?" look the same whether or not an address has an account.
- **Text from checked sites** is escaped, and the page's security policy blocks scripts and styles inside it.
- **Reports are private** unless their owner shares them. Nothing asks for access to anyone's code.
- **Limits:** 10 checks a day for each person, 5 a day for a site nobody has confirmed, and 100 MB for each check.

**Known limit:** Chromium's own sandbox is off, because most free hosts do not allow it. The container is the protection instead, and the browser is started without the server's secrets. Do not run the website on a machine that holds other important things.
