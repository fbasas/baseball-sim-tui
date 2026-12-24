# Deploying to Railway

One service built from the `Dockerfile`, with a 3 GB volume at `/data` for
saved games and leagues, with room for real-game data (an estimated 1.1 to
1.2 GB for every season). The player database is inside the image. Everything is
described in `.railway/railway.ts`.

Railway's older `railway.json` / `railway.toml` files are deprecated, so this
uses [infrastructure as code](https://docs.railway.com/infrastructure-as-code.md)
instead. That file is **not** applied by a git push; it changes Railway only
when someone runs `railway config apply`.

These steps have not been run yet. The image and the types in `railway.ts` have
been checked, but no Railway project exists.

## Cost

The [Hobby plan](https://docs.railway.com/pricing/plans.md) is $5 a month and
includes $5 of usage. This service should stay inside that:

| Item | Rate | Estimate if it never slept |
| --- | --- | --- |
| Memory, about 45 MB measured in a test container (assume 100 MB) | $10 per GB | $1.00 |
| Volume, 3 GB | $0.15 per GB | $0.45 |
| CPU, nearly idle between plays | $20 per vCPU | under $1 |
| Total | | up to about $2.50 |

The $5 of usage is shared by every project in the workspace. If the others
already use it up, this service's usage is billed on top. Hobby allows volumes
of up to 5 GB. A volume can be made larger later, but making it smaller loses
data.

The service is set to sleep when idle, which lowers this further. The first
visit after a sleep is slow and can show an error once; reload if it does. Set
a usage limit in the workspace settings as a hard stop.

The AI announcer is billed separately, by Anthropic, and only if you add a key.
It costs about $1 a game, and the app stops at $5 a day unless you set
`ANNOUNCER_DAILY_CAP`. It also adds about 60 MB of memory while in use. A spending limit on the key itself, in the Claude Console,
is a hard stop.

## First deployment

1. Merge to `main`. Railway builds from that branch.
2. In Railway, create an empty project and give Railway's GitHub app access to
   this repository.
3. With Node and a Railway CLI that has the `config` command (5.23.3 does,
   4.5.4 does not), in this folder:

   ```sh
   npm install --no-save railway
   railway login
   railway link            # choose the new project
   railway config plan     # shows what would be created
   railway config apply    # creates the service and the volume
   ```

4. In the service's **Variables**, set `APP_PASSWORD` and deploy the change.
   The first deployment fails without it, on purpose: the app refuses to start
   on Railway with no password. Wrong guesses are not limited, so use a long
   random one, for example from `openssl rand -base64 24`.
   For the AI announcer, also set `ANNOUNCER_API_KEY` there. Leave it out and
   the app uses its canned lines. `ANNOUNCER_DAILY_CAP` goes there too. (Whether
   `railway config apply` accepts these two before they are set is untested.)
5. In **Settings > Networking**, generate a domain. Open it, sign in with any
   user name and the password, and play a game.
6. In **Settings > Source**, turn on **Wait for CI**, so a push to `main`
   deploys only after the tests pass.

After that, every push to `main` deploys by itself. Expect a short gap in
service each time, because a volume can be attached to only one copy at once.

## If you prefer the dashboard

Create a service from the repository (it finds the `Dockerfile`), add a 3 GB volume
mounted at `/data`, set the health check path to `/api/health`, turn on
Serverless, set `RAILWAY_DEPLOYMENT_DRAINING_SECONDS` to 65, then follow steps 4 to 6.

## Real games

These go on the volume, not in the image. After the first deployment, open a
shell in the running service with [`railway ssh`](https://docs.railway.com/cli/ssh)
and run, for example:

```sh
python scripts/build_retro_db.py --start 1970 --end 1979 --skip-existing
```

A season takes 6 to 14 MB. The 1 GB volume can't hold every season (an estimated
1.1 to 1.2 GB) as well as the saves, so for that raise `sizeMB` in
`.railway/railway.ts` first. These steps have not been run on Railway.

## Backups

All saves are in `/data/app.sqlite`, including the announcer's calls.
`/data/commentary.sqlite` holds what it has spent and calls it can reuse. Turn on backups in the volume's settings.
