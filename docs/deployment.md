# Deploying the public demo

The demo runs on free plans: the database at Supabase, the API and dashboard at Render. **Only the
demo can be deployed.** The internal application stays on DMVMA's own computer; its API refuses to
start with any other address.

Nothing deploys by itself. `render.yaml` turns automatic deployment off, and pushing to GitHub
starts tests only.

## What you need

- A Supabase account and a Render account, both free. Give Render access to this repository only.
- The project set up locally as in the [README](../README.md#set-up-for-development).
- About 45 minutes.

| Free plan | Limit (checked December 2026) |
|---|---|
| Render web service | Sleeps after 15 minutes without visitors, then needs about a minute. 750 hours a month. |
| Supabase database | 500 MB, two active projects. Pauses after about a week with little activity; you restart it in its dashboard. |

If either service asks for a paid plan, stop. The demo does not need one.

## 1. Database (Supabase)

1. Create a **new, empty** project for the demo, in an East US region. Never use a project that holds
   other data. Let Supabase generate the database password and keep it in a password manager.
2. **Integrations → Data API:** switch it off. The demo does not use it.
3. **Database Settings → SSL Configuration:** switch on "Enforce SSL on incoming connections" and
   download the certificate.
4. **Connect → Session pooler:** note the host, for example `aws-0-REGION.pooler.supabase.com`, and the
   project reference in the user name (`postgres.PROJECTREF`). Use port **5432**. The direct
   connection does not work from Render, because it needs IPv6.

## 2. Invented data

Choose a second password for the API's restricted login, with 16 or more letters and digits only.
From `backend/`, in your own terminal:

```bash
read -rs -p "Supabase password: " OWNER; echo
read -rs -p "New API password: " DEMO_API_PASSWORD; echo; export DEMO_API_PASSWORD
export DEMO_OWNER_DATABASE_URL="postgresql+pg8000://postgres.PROJECTREF:$OWNER@HOST:5432/postgres"
export DEMO_DATABASE_CA_FILE="path/to/the/certificate.crt"
../.venv/Scripts/python -m dmvma_intel.demo_seed
unset OWNER DEMO_API_PASSWORD DEMO_OWNER_DATABASE_URL
```

If the Supabase password has special characters, they must be percent-encoded in the address.

The tool creates the tables, fills in the invented organizations, creates the restricted login
`dmvma_demo_api` and removes all rights from Supabase's web roles. It refuses a database that already
holds other data.

## 3. API and dashboard (Render)

1. **New → Blueprint**, and choose this repository. Render reads `render.yaml`.
2. Render asks for two values:

   | Setting | Value |
   |---|---|
   | `API_DATABASE_URL` | `postgresql+pg8000://dmvma_demo_api.PROJECTREF:API_PASSWORD@HOST:5432/postgres` |
   | `API_DATABASE_CA` | The whole text of the certificate file, including the BEGIN and END lines |

   Use the restricted login here, **never** `postgres`.
3. Compare the two addresses that Render assigns with `render.yaml`. If a name was taken, Render may
   assign a different one. Then change `API_CORS_ORIGINS` (dashboard address) and `WEB_API_URL` (API
   address) and deploy both again.

## 4. Check it

```bash
API=https://strategic-intelligence-demo-api.onrender.com/api/v1
curl -s $API/health                                   # {"status":"ok"}
curl -s $API/ready                                    # the database answers
curl -s -o /dev/null -w "%{http_code}\n" $API/organizations   # 401: nothing without a session
```

Then open the dashboard:

- The yellow "Demo" banner is at the top, and no page shows an error.
- Reloading a page such as `/organizations` works.
- As "Reviewer", open a finding: the page says that this demo is read-only.

## Later

| Task | How |
|---|---|
| Publish a new version | Render → each service → **Manual Deploy**. If a migration changed, repeat step 2 first. |
| Go back | Render → the service → **Events** → **Rollback** on an earlier deploy |
| Restore the invented data | Repeat step 2 |
| Change the API password | Repeat step 2 with a new one, then update `API_DATABASE_URL` |
| Allow visitors to decide | `API_DEMO_ALLOW_REVIEWS=true`. The data resets when someone enters 30 minutes or more after the last reset. |
| The demo shows an error after a quiet week | Restart the paused project in Supabase |
| Take it down | Delete both Render services and the Supabase project. Nothing of value is lost. |

## Never do this

- Upload a database backup, or anything from `data/` or `private/`, to Render or Supabase.
- Put the values of `.env` or `private/local/` into Render.
- Point `DEMO_OWNER_DATABASE_URL` at the internal database. The tool refuses, but do not rely on it.
