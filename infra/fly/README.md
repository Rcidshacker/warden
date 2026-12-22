# Fly.io deployment

**None of this has been deployed or tested on Fly.io.** No Fly account was used. The image was built and started locally on 2026-12-22 (it runs as the user `warden`, and both processes refuse to start without their settings). The commands come from the Fly documentation and may need correction on first use.

## Why two apps

Fly secrets belong to an app: they are "available as environment variables at runtime on every Machine belonging to that Fly App" (https://docs.fly.io/apps/secrets). Two process groups in one app would both see the writer key, so the worker (`warden-worker`) and the apply service (`warden-apply`) are separate apps.

App names are unique across Fly. If one is taken, change `app` in the `.toml` file and every `-a` below. `tests/test_deploy_config.py` checks that they match.

## Before the first deploy

- flyctl is installed and you are logged in.
- The migrations are applied to the hosted database, and `warden_worker` and `warden_applier` have passwords.
- The agents are registered in that database (`uv run warden registry sync`).
- Both database URLs use the Supabase **session mode** pooler or a direct connection, port **5432**, never 6543 (decision D35). The URL must log in as `warden_worker` or `warden_applier`.

Run every command in PowerShell from the `Warden` folder. Secret values are typed at a prompt, so they do not enter the command history. They are visible on screen while you type. Never pipe `.env` into Fly: it would give one app the other app's credentials.

## Create the apps

```powershell
fly apps create warden-worker
```

```powershell
fly apps create warden-apply
```

## Worker secrets

```powershell
"WARDEN_WORKER_DATABASE_URL='$(Read-Host 'Worker database URL, port 5432')'" | fly secrets import -a warden-worker --stage
```

```powershell
"WARDEN_REPOS='$(Read-Host 'name=owner/repo, comma separated')'" | fly secrets import -a warden-worker --stage
```

```powershell
"WARDEN_MODEL='$(Read-Host 'LiteLLM model name')'" | fly secrets import -a warden-worker --stage
```

Set the key for the provider of that model. For Gemini use the name `GEMINI_API_KEY`, for NVIDIA `NVIDIA_NIM_API_KEY`.

```powershell
"ANTHROPIC_API_KEY='$(Read-Host 'Model API key')'" | fly secrets import -a warden-worker --stage
```

```powershell
"GITHUB_READ_APP_ID='$(Read-Host 'Read App ID')'" | fly secrets import -a warden-worker --stage
```

```powershell
"GITHUB_READ_APP_PRIVATE_KEY_B64=$([Convert]::ToBase64String([IO.File]::ReadAllBytes((Read-Host 'Full path of the read App .pem file'))))" | fly secrets import -a warden-worker --stage
```

A model with no known price also needs `WARDEN_ALLOW_UNPRICED` set to `1`. That switches off the cost cap for it.

## Apply service secrets

```powershell
"WARDEN_APPLIER_DATABASE_URL='$(Read-Host 'Applier database URL, port 5432')'" | fly secrets import -a warden-apply --stage
```

```powershell
"WARDEN_REPOS='$(Read-Host 'name=owner/repo, comma separated')'" | fly secrets import -a warden-apply --stage
```

```powershell
"GITHUB_WRITE_APP_ID='$(Read-Host 'Write App ID')'" | fly secrets import -a warden-apply --stage
```

```powershell
"GITHUB_WRITE_APP_PRIVATE_KEY_B64=$([Convert]::ToBase64String([IO.File]::ReadAllBytes((Read-Host 'Full path of the write App .pem file'))))" | fly secrets import -a warden-apply --stage
```

## Deploy

`--ha=false` creates one Machine. Add `--primary-region <code>` to choose a region near the Supabase project.

```powershell
fly deploy . --config infra/fly/apply.toml --ha=false --no-public-ips
```

```powershell
fly deploy . --config infra/fly/worker.toml --ha=false --no-public-ips
```

## Check

Each app must show exactly one Machine. The worker must never have more than one.

```powershell
fly status -a warden-worker
```

```powershell
fly scale count 1 -a warden-worker
```

```powershell
fly logs -a warden-worker
```

Each process holds only its own secrets:

```powershell
fly ssh console -a warden-worker -C "/app/.venv/bin/python -m warden.tools.check_env worker"
```

```powershell
fly ssh console -a warden-apply -C "/app/.venv/bin/python -m warden.tools.check_env applier"
```

The processes run as the user `warden`. The Fly documentation used here does not state who owns a file written from a secret, so check that this user can read the key. `fly ssh` logs in as root unless you pass `--user`.

```powershell
fly ssh console -a warden-worker --user warden -C "sh -c 'test -r /secrets/github-read-app.pem && echo readable || echo NOT-readable'"
```

```powershell
fly ssh console -a warden-apply --user warden -C "sh -c 'test -r /secrets/github-write-app.pem && echo readable || echo NOT-readable'"
```

## Roll back

Find the image of the last good release:

```powershell
fly releases -a warden-worker --image
```

Deploy that image again, replacing `<image>`. For the apply service use `warden-apply` and `apply.toml`.

```powershell
fly deploy . --config infra/fly/worker.toml --image <image> --rollback --ha=false --no-public-ips
```

A rollback uses the current `.toml` file and the current secrets, and does not undo database migrations. DBOS only recovers pending runs of the same `WORKFLOW_VERSION` (`src/warden/processes.py`, decision D47). If that number differs between the two releases, check for runs waiting on approval first.

## Remove everything

These destroy the apps with their Machines and secrets, and cannot be undone.

```powershell
fly apps destroy warden-worker
```

```powershell
fly apps destroy warden-apply
```

Then revoke both GitHub App private keys and change the two database passwords.

## Limits

- Fly also puts every secret in the Machine's environment, so each process can read its own private key there in base64 as well as in the file.
- Anyone who can deploy an app or open `fly ssh` on it can read its secrets.
- The only outbound traffic limit is the in-process guard in `src/warden/egress.py` (the worker allows the model APIs, GitHub and its database). These files configure no network-level rule.
