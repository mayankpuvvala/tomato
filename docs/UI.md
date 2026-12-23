# Admin UI

## The style is an assumption
The request was "the new type of UI that I see on X", with no example. A search of X returned no posts, so nothing here
proves which style was meant. **Assumption:** the dark, minimal "Linear / Vercel / shadcn" dashboard style: near-black
neutral surfaces, hairline borders, one accent colour, a bento grid of stat tiles and charts, a sidebar, and a Ctrl+K
command palette. If that is not the one, send a screenshot or a post link; the look is meant to be swapped.

## Swapping the look
- `tomato/web/theme.css` holds every colour, radius, font, shadow and the background glow as CSS variables, for dark
  (default) and light (`data-theme="light"`). A new palette is an edit to this file only.
- `tomato/web/app.css` holds layout and component shapes and takes all colours from those variables.
- Charts read `--chart-1`, `--chart-2`, `--muted-foreground` and `--border`.
- A structurally different style (for example glass or brutalist) would also need `app.css`; `app.js` should not change.

## Files
No build step, no CDN. The control service serves `GET /` (`index.html`) and `/static/*` (the `tomato/web` folder, public:
it holds only UI code). A meta Content-Security-Policy allows same-origin resources only.

| File | What |
|------|------|
| `tomato/web/index.html` | Shell, loads the files below |
| `tomato/web/app.js` | All views (React + htm) |
| `tomato/web/theme.css`, `app.css` | Tokens, components |
| `tomato/web/vendor/` | Third-party code, licence texts in `vendor/licenses/` |

Rule: all data is rendered as React text. No `innerHTML` or `dangerouslySetInnerHTML`.

## Views
- **Dashboard** (super admin): requests, p50, p95, error rate, cache hit rate, fallbacks; 1h / 24h / 7d window
  (`/admin/stats?hours=`); spend by team; provider failures; A/B table. The two charts are drawn from the latest 500
  traces (`/admin/traces`), so they do not follow the time window; the card note says how many traces they show.
- **Teams**: create (name, INR budget, optional token budget, routing policy, blocked topics), new key, usage, Keys, Edit
  policy (token budget field, empty = no limit, plus a JSON patch of budget, routing, topics, cache, routes, shadow, A/B).
  **Keys** opens a dialog listing the team's keys (id, prefix, requests per minute, active or revoked) with **Revoke** on
  each active key, after a confirmation.
- **Prompts**, **Evals**: save versions, promote, datasets (`contains`, `exact` or `json_schema`), runs (accuracy,
  latency, cost, errors, schema compliance).
- **Shadow** (super admin): primary vs shadow model (samples, errors, word-overlap similarity, latency, INR) and the
  latest 20 sample pairs, PII redacted. Shadow traffic is switched on per team in Edit policy. Refreshes every 5 s.
- **Traces**: table with a text filter over the loaded 100 rows; a side sheet shows one trace.
- **My team** (team admin): budget bar, usage, policy, new key, keys, revoke.
- Everywhere: Ctrl+K (Cmd+K) palette for navigation, theme and sign out; dark / light toggle (kept in `localStorage`);
  errors and confirmations as toasts.

## Reused code and sources
Only MIT, Apache-2.0 and ISC code. No repository script or package install script was run.

| Source | Licence | What was taken |
|--------|---------|----------------|
| [React / ReactDOM 18.3.1](https://github.com/facebook/react) (npm tarball) | MIT | `vendor/react*.production.min.js`, unmodified |
| [htm 3.1.1](https://github.com/developit/htm) (npm tarball) | Apache-2.0 | `vendor/htm.js`, unmodified |
| [uPlot 1.6.32](https://github.com/leeoniya/uPlot) (npm tarball) | MIT | `vendor/uPlot.iife.min.js`, `uPlot.min.css`, unmodified |
| [Lucide, lucide-static 0.460.0](https://github.com/lucide-icons/lucide) (npm tarball) | ISC (parts MIT, Feather) | Path data of the icons used, in `vendor/icons.js` |
| [cmdk](https://github.com/pacocoursey/cmdk) @ `dd2250e` | MIT | `cmdk/src/command-score.ts` to `vendor/command-score.js` (types removed, exposed on `window`); the palette's keyboard behaviour follows cmdk, its component code is not used |
| [shadcn/ui](https://github.com/shadcn-ui/ui) @ `b37b8de` | MIT | Zinc light/dark colour values (`apps/v4/registry/themes.ts`) in `theme.css`; card, button, input, table, badge and command metrics rewritten as plain CSS in `app.css` |
| [Tremor](https://github.com/tremorlabs/tremor) @ `ca4d588` | Apache-2.0 | `src/components/BarList/BarList.tsx`: layout and bar-width rule, rewritten in htm (changed: no links, click or animation) |

## Screenshots
Taken with Playwright against the local stack with mock providers, in `docs/screenshots/`: login, dashboard (dark, light,
phone width), command palette, teams, policy dialog, prompts, evals, traces, trace detail, my team, and:

![Team Keys dialog](screenshots/14-team-keys.png)

![Shadow view](screenshots/15-shadow.png)
