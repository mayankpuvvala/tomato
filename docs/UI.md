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
Shared by all screens: tables with search, filter tabs, column sorting and paging; forms in dialogs; loading skeletons;
empty states that say what to do next; messages that stay visible above an open dialog; a sticky header; dark and light
themes; a narrow layout with a horizontal nav. Ctrl+K (Cmd+K) opens the command palette.

- **Dashboard** (super admin): requests, p50, p95, error rate (red from 1%, amber for any server error), cache hit rate,
  fallbacks; 1h / 24h / 7d window (`/admin/stats?hours=`); latency and volume charts from the latest 500 traces
  (`/admin/traces`), with no line drawn across quiet spells and values on hover; spend by team (top 8, the rest summed,
  "All" to expand); provider failures; A/B table.
- **Teams**: search, All / Product / Eval test tabs, sort, 15 per page. New team, new key, usage, keys (revoke after a
  confirmation) and policy (token budget, empty = no limit, plus a JSON patch) open in dialogs.
- **Prompts**: search, versions as cards with the live one marked, Promote, New version (starts from the latest text).
- **Evals**: datasets, New dataset, New run; runs with accuracy bars, the best row marked when results differ.
- **Shadow** (super admin): primary vs shadow model and the latest 20 sample pairs, PII redacted. With no samples it
  shows the steps to switch shadow traffic on.
- **Traces**: latest 100 with search, Errors / Cache hits / Fallbacks tabs, sort, 20 per page. A row opens a side sheet:
  latency, overhead, cost, tokens, a timeline of gateway overhead and each provider attempt, input, output (a small
  Markdown subset built as React elements), details and the raw JSON (collapsed).
- **My team** (team admin): budget bar, usage, policy, keys.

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
