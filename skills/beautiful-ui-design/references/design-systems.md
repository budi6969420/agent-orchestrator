# Design systems, DESIGN.md, and install commands

## Brief → design system map

Reach for the *official* package when the brief matches its ecosystem. Don't hand-roll CSS that reimplements a system that already ships one, and don't import a system's tokens and then override most of them.

| Brief reads as... | Reach for | Install |
|---|---|---|
| Microsoft / enterprise SaaS / dashboards | Fluent UI | `npm i @fluentui/react-components` (or `@fluentui/web-components` framework-free) |
| Google-ish UI, Material-flavored product | Material 3 | `npm i @material/web` |
| IBM-style B2B / enterprise analytics | Carbon | `npm i @carbon/react @carbon/styles` |
| Shopify app surfaces | Polaris | `npm i @shopify/polaris` or the web-component CDN build |
| Atlassian / Jira-style product | Atlaskit | `npm i @atlaskit/tokens` plus the relevant `@atlaskit/*` packages |
| GitHub-style devtool / community page | Primer | `npm i @primer/css` (product) or `@primer/react-brand` (marketing) |
| UK public-sector service | GOV.UK Frontend | `npm i govuk-frontend` |
| US public-sector / trust-first | USWDS | `npm i uswds` |
| Fast local-business / agency MVP | Bootstrap 5.3 | CDN or `npm i bootstrap` |
| Modern accessible React foundation | Radix Themes | `npm i @radix-ui/themes` |
| Modern SaaS where you own the components | shadcn/ui | `npx shadcn@latest add <component>` - never leave it in default unstyled state |
| Tailwind-based modern SaaS / indie build | Tailwind v4 + `dark:` variant | `npm i tailwindcss @tailwindcss/postcss` (v4: don't use the old `tailwindcss` PostCSS plugin name) |

One system per project. Never mix two component libraries' primitives in the same component tree (no shadcn components inside a Material 3 app, no Fluent React next to Carbon).

## When the brief is an aesthetic, not a system

There's no official package for these - build honestly with native CSS/Tailwind and say in comments what's borrowed inspiration versus an official spec:

- **Glassmorphism** - `backdrop-filter` + layered borders + highlight overlays; provide a solid-fill fallback under `prefers-reduced-transparency`.
- **Bento grids** - CSS Grid with mixed cell sizes; size cells to actual content count, never leave an empty cell.
- **Brutalism** - native CSS, monospace, raw borders.
- **Editorial/magazine** - serif type (see the serif-discipline note below), asymmetric grid, generous whitespace.
- **Dark tech / hacker** - mono + accent neon, terminal motifs.
- **Apple "Liquid Glass"** - Apple documents this for Apple platforms only; there is no official web package. Web implementations are approximations (`backdrop-filter` + layered borders + inner highlight) - label them as such rather than implying an official spec.

**Serif discipline**: serif is discouraged as a *default* even for "creative" briefs - that's the most over-tested AI tell. Use serif only when the brand brief names one explicitly, or the aesthetic is genuinely editorial/luxury/heritage and you can say why this specific serif fits this specific brand. Rotate which serif you reach for across projects rather than reusing the same one (Fraunces and Instrument Serif specifically are over-used LLM defaults, avoid them as a first choice).

## DESIGN.md: reusable per-project design systems

[DESIGN.md](https://stitch.withgoogle.com/docs/design-md/overview/) (a convention popularized by Google Stitch, catalogued at [VoltAgent/awesome-design-md](https://github.com/VoltAgent/awesome-design-md)) is a plain-markdown file dropped at a project's root that records its design language so any agent can build consistent UI without re-deriving it. It typically covers:

1. Visual theme and atmosphere (mood, density, philosophy)
2. Color palette and roles (semantic name, hex, functional role)
3. Typography rules (families, full hierarchy table)
4. Component stylings (buttons, cards, inputs, nav, with states)
5. Layout principles (spacing scale, grid, whitespace philosophy)
6. Depth and elevation (shadow system, surface hierarchy)
7. Do's and don'ts (guardrails and anti-patterns for this specific brand)
8. Responsive behavior (breakpoints, touch targets, collapsing strategy)
9. A quick agent prompt guide (color reference, ready-to-use prompts)

If a project already has a `DESIGN.md`, it overrides the general guidance in this skill - it's that project's specific, deliberate answer to the questions this skill otherwise has to guess at. If a project doesn't have one but clearly would benefit (an established brand, recurring UI work across many tasks), offer to write one distilled from the delivered work rather than re-deriving the system from scratch every time.
