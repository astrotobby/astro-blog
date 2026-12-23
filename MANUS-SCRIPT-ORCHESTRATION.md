# Manus four-account integration

## Purpose

The long-form pipeline can use four independent Manus Free accounts as a small editorial team. The integration uses the official Manus API v2 directly from Python—no browser automation, browser cookies, desktop session, or manual approval step is required for the configured text-only tasks.

The four roles are:

| Account secret | Role | Output |
|---|---|---|
| `MANUS_API_KEY_1` | Source auditor | Supported facts, chronology, conflicts, unknowns and context |
| `MANUS_API_KEY_2` | Story architect | Hook, central question, 4-6 narrative movements, payoff and repetition risks |
| `MANUS_API_KEY_3` | Scriptwriter | Title, short description, tags and 800-1,300-word spoken narration (5-10 minutes) |
| `MANUS_API_KEY_4` | Independent editor | Hook, story arc, retention, pacing, specificity, payoff and clarity scores; unsupported claims and repeated ideas |

Accounts 1 and 2 run in parallel. Account 3 writes from both outputs. Account 4 independently scores the script against the original evidence. The existing long-form quality gate then decides whether to accept or revise the narration.

## Why the integration uses Lite

Manus documents that personal Free accounts are downgraded to the `lite` agent profile, regardless of a requested higher profile. Daily refresh credits are only usable by Manus 2.0 Lite. The API client explicitly requests `agent_profile: "lite"` on every task.

The current Manus Help Center states that the Free plan provides 300 daily refresh credits, but the monthly consumption limit for those daily refresh credits is 1,500 credits per Free account. Unused daily refresh credits do not roll over. Therefore, four accounts should be budgeted as a pooled resource with up to 1,200 daily refresh credits available on a refresh day, but a maximum of 6,000 daily-refresh credits per month across all four accounts—not 1,200 credits every day indefinitely.

Free accounts also support one concurrent task each. The integration never starts more than one task on an individual account at a time. It checks for an existing task and checks available credits before starting work. It reserves 25 credits per account by default.

Manus task credits are affected by LLM tokens, virtual machines and third-party APIs. This integration asks Manus to work only with the source evidence already assembled by the pipeline. It instructs the agents not to browse, run code, use connectors, create files, or perform external actions in order to keep the work text-focused.

## One-time setup

Create one API key in the Developers settings of each of the four Manus accounts. Manus documents that API keys are shown only once and should be stored in a secrets manager.

In the GitHub repository `astrotobby/AI-GEMS`, open **Settings → Secrets and variables → Actions → New repository secret** and add these four names:

- `MANUS_API_KEY_1`
- `MANUS_API_KEY_2`
- `MANUS_API_KEY_3`
- `MANUS_API_KEY_4`

Paste each account's API key into its matching secret. Never commit the keys or place them in a workflow file. The workflow already maps these secret names into the long-form job environment. No additional account login or repeated authorization is expected after this one-time setup.

When all four keys are present, the Manus pool enables automatically. If one or more keys are missing, an account is already busy, an account is below its credit reserve, or Manus is temporarily unavailable, the pipeline falls back to its existing configured free text provider.

## Reliability and credit controls

The client is in `scripts/manus_pool.py`; regression tests are in `scripts/test_manus_pool.py`.

It uses the official endpoints:

- `POST /v2/task.create` to create a private Lite task with structured JSON output.
- `GET /v2/task.list` to respect the one-active-task-per-account limit.
- `GET /v2/task.listMessages` to track progress and retrieve the structured output.
- `GET /v2/task.detail` to verify completion, background jobs and task credit usage.
- `GET /v2/usage.availableCredits` to check each account's current balance and refresh credits.

Task IDs and structured results are saved in `state/longform/manus_tasks.json`. That state is persisted with the long-form ledger and uploaded as a workflow artifact. If a task is interrupted after creation, the next attempt resumes polling the saved task ID instead of spending credits to create a duplicate. If the task-create request times out and its outcome is unknown, that stage is quarantined to prevent a duplicate submission.

A task that pauses for a question or action confirmation is treated as incomplete; the unattended workflow does not approve unknown actions or invent answers. API keys are not written to the ledger or logs.

## Visual production remains separate

Manus is used for editorial and script work, not for generating replacement video scenes. Finished long-form videos still require unique, actively moving real-world footage from the approved stock-video sources. Static images, image slideshows, generated stills, pan/zoom stills, generated AI scenes, motion cards and repeated or looped clips are not accepted as final scene media. The existing footage-motion and global no-reuse checks remain authoritative.

## Official documentation

- [Manus API v2 introduction](https://open.manus.ai/docs/v2/introduction)
- [API authentication and API-key setup](https://open.manus.ai/docs/v2/authentication)
- [Task creation and Lite profile behaviour](https://open.manus.ai/docs/v2/task.create)
- [Task lifecycle and polling](https://open.manus.ai/docs/v2/task-lifecycle)
- [Structured output](https://open.manus.ai/docs/v2/structured-output)
- [Available credit balance](https://open.manus.ai/docs/v2/usage.availableCredits)
- [API rate limits](https://open.manus.ai/docs/v2/rate-limits)
- [Manus Free-plan and credit rules](https://help.manus.im/en/articles/11711097-what-are-the-rules-for-credits-consumption-and-how-can-i-obtain-them)
- [Manus membership pricing and Free-plan limits](https://help.manus.im/en/articles/11711111-what-is-the-current-membership-pricing-for-manus)
