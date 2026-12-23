# Security

What is protected: DMVMA's internal information, unreviewed research, provider keys, and the
integrity of review decisions. Design reasons are in
[architecture.md](architecture.md#phase-6-web-api-and-access-control).

## Two environments that cannot mix

| | Internal | Public demo |
|---|---|---|
| Data | Real | Invented by `demo_seed.py` |
| Reachable from | The same computer only (127.0.0.1) | The internet, once deployed |
| Sign-in | Supabase Auth, run locally, no public sign-up | One click as a fictional viewer or reviewer |
| Administrator | Yes | Does not exist, and the database forbids the role |
| Review decisions | Permanent, under the signed-in name | Off by default. If on, they reset themselves. |

What keeps them apart:

- The database itself is marked `internal` or `demo`. The API refuses to start on the wrong one, and
  the demo tool refuses to write to a database that is marked internal or holds unmarked data.
- In internal mode the API accepts loopback addresses only: for itself, the database, the sign-in
  server and the dashboard. The internal dashboard cannot be built with another address.
- The demo API refuses to start next to `private/`, `data/` or `.env`, or with provider keys set.
- Images are built from an explicit list of files (`.dockerignore`), so private folders never reach
  Docker. `scripts/check_builds.py` checks builds and images again afterwards.
- The deployment file `render.yaml` describes the demo only.

## Who may do what

| Role | Can do |
|---|---|
| Viewer | Read approved findings, benchmarks and published recommendations |
| Reviewer | Also read drafts and research usage, and approve or reject |
| Administrator | Also change other people's access (internal only) |

Each request passes three checks: a signed token that says *who* it is, the role looked up for that
person, and PostgreSQL row-level security, which looks up the role again. Hiding a menu item is
never the protection. Tests call every route with every role, directly.

- Removing access works from the next request, because roles are not in the token.
- A reviewer's name comes from the token. A request cannot supply another one.
- A decision is refused if the content changed since the reviewer opened it.
- Not even an administrator's session can edit findings, scores or the review history.

## Secrets

| Secret | Where it is | Who can read it |
|---|---|---|
| Provider keys, owner database login | `.env` | Pipeline on the command line. The API never loads this file. |
| Internal API and sign-in secrets | `private/local/` | The two containers that need them |
| Demo database login | Render's settings | The demo API. It can reach invented data only. |

None of these is in the repository, in an image, in a log or in the dashboard. Pull requests and
every push are scanned with gitleaks.

## Outside services

- Only public information leaves the computer, through one gate in the code. Internal text is
  blocked unless DMVMA has authorized it.
- Web page text is treated as untrusted at every step: marked as data for the model, which has no
  tools and a fixed output format, and shown in the dashboard as plain text only.
- The dashboard cannot start research, call a model or spend money.

## Containers and the network

- Our containers run without root rights, with a read-only file system and without extra
  capabilities.
- The demo API accepts a database on another machine only over TLS with a checked certificate.
- On Supabase, the seed tool removes all rights from the roles behind Supabase's own web API. Turn
  that API off as well (see [deployment.md](deployment.md)).
- The page's content security policy lets it contact only its own API and sign-in server.

## Remaining risks

- **Whoever controls the computer controls the data.** Use disk encryption, a screen lock and your own
  Windows account. Backups in `private/backups/` are not encrypted by this project.
- **The internal connection is plain HTTP.** That is acceptable only because it never leaves the
  computer. Opening it to others needs HTTPS and a new security review.
- **Code that takes over the API process** could claim any user id toward the database.
- **The demo's request limit** trusts an address that can be faked. A shared ceiling limits the
  effect, but a determined visitor can make the free demo unavailable.
- **The AI coding assistant used in development** has read private project inputs (see the
  [README](../README.md#data-handling)). The application cannot undo that.
- No outside expert has tested the application's security.
