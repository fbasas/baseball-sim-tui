# Deploying to Railway

One service built from the `Dockerfile`, with a 3 GB volume at `/data` for
saved games and leagues, with room for real-game data (an estimated 1.1 to
1.2 GB for every season). The player database is inside the image. Everything is
described in `.railway/railway.ts`.

Railway's older `railway.json` / `railway.toml` files are deprecated, so this
uses [infrastructure as code](https://docs.railway.com/infrastructure-as-code.md)
instead. That file is **not** applied by a git push; it changes Railway only
when someone runs `railway config apply`.

The site has been live since 2026-12-28, in a Railway project called
`baseball-radio`. The steps below are for setting it up again elsewhere.

Before any `railway config apply`, check with `railway status` that this folder
is linked to that project, and read `railway config plan`. Apply deletes whatever
the file leaves out. For the live site the plan should be empty; stop if it lists
anything destructive. One exception: until it is removed, the plan should offer to
delete `APP_PASSWORD`, left from when the site had a login. That one is safe. The volume's region is named in the file for that reason:
without it, the plan wanted to clear the region.

## Cost

The [Hobby plan](https://docs.railway.com/pricing/plans.md) is $5 a month and
includes $5 of usage. This service should stay inside that:

| Item | Rate | Estimate if it never slept |
| --- | --- | --- |
| Memory, about 45 MB measured in a test container (assume 100 MB) | $10 per GB | $1.00 |
| Volume, if all 3 GB are used | $0.15 per GB | $0.45 |
| CPU, nearly idle between plays | $20 per vCPU | under $1 |
| Total | | up to about $2.50 |

Railway charges for the storage used, not the size set. If other projects in the
workspace already use up the $5, expect this service's usage to be billed on top.
Hobby allows volumes of up to 5 GB. A volume can be made larger later, but can't
safely be made smaller.

The service is set to sleep when idle, which lowers this further. The first
visit after a sleep is slow and can show an error once; reload if it does. Set
a usage limit in the workspace settings as a hard stop.

The AI announcer is billed separately, by Anthropic, and only if you add a key.
It costs about $1 a game, and the app stops at $5 a day unless you set
`ANNOUNCER_DAILY_CAP`. It also adds about 60 MB of memory while in use. A
spending limit on the key itself, in the Claude Console, is a hard stop.

## First deployment

1. Merge to `main`. Railway builds from that branch.
2. In Railway, create an empty project and give Railway's GitHub app access to
   this repository.
3. With Node and a Railway CLI that has the `config` command (5.23.3 and
   5.91.2 do, 4.5.4 does not), in this folder:

   ```sh
   npm install --no-save railway
   railway login
   railway link            # choose the new project
   railway config plan     # shows what would be created
   railway config apply    # creates the service and the volume
   ```

4. For the AI announcer, set `ANNOUNCER_API_KEY` in the service's **Variables**
   and deploy the change. The site has no login, so anyone with the address can
   spend on that key, up to $5 a day. The ballpark voice has its own limit, $6 a
   day, so with both keys strangers could spend $11 a day. Leave it out and the app uses its
   canned lines. `ANNOUNCER_DAILY_CAP` goes there too, and so do
   `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID` and `SPEECH_DAILY_CAP` for the
   ballpark voice. Any other variable you add there must also be listed in
   `railway.ts`, or an apply could remove it.
5. In **Settings > Networking**, generate a domain. Open it and play a game.
   Anyone with the address can also play or delete every saved game.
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

A season takes 6 to 14 MB. The 3 GB volume should hold every season (an
estimated 1.1 to 1.2 GB) as well as the saves. These steps have not been run on
Railway.

## Backups

All saves are in `/data/app.sqlite`, including the announcer's calls.
`/data/commentary.sqlite` holds what it has spent and calls it can reuse. Turn on backups in the volume's settings.
