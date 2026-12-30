---
name: beautiful-ui-design
description: Anti-slop taste and workflow for building, styling, or redesigning any UI - landing pages, portfolios, marketing sites, dashboards, app screens, component libraries. Use this whenever building or touching UI, even when the request doesn't say "beautiful" or "premium": "build me a page", "make this look better", "add a pricing section", "clone this screenshot", "redesign our homepage". Also use it to review or audit existing UI code for generic AI-design tells before shipping.
---

# Beautiful UI Design

Most AI-generated UI looks the same: centered hero over a dark mesh gradient, three identical feature cards, Inter font, purple glow buttons, an em-dash in the headline. This skill exists to break that default and produce interfaces that read as designed on purpose, not templated.

Synthesized from four sources: [tasteskill](https://www.tasteskill.dev/) / [Leonxlnx/taste-skill](https://github.com/Leonxlnx/taste-skill) (anti-slop frontend rules and image-first workflow), [Vercel's web-design-guidelines](https://github.com/vercel-labs/agent-skills/blob/main/skills/web-design-guidelines/SKILL.md) (review workflow), and [VoltAgent/awesome-design-md](https://github.com/VoltAgent/awesome-design-md) (the DESIGN.md convention). Full detail lives in `references/` - read the relevant file before it matters, not all of them up front.

## 0. Figure out what's actually being asked before writing anything

Read the brief the way a designer would, not the way a template picker would:

- **What kind of page is this** - landing (SaaS / consumer / agency), portfolio, dashboard, redesign, editorial?
- **What vibe words did the user use** - "minimalist", "Linear-style", "brutalist", "premium", "playful", "serious B2B"?
- **What references did they give** - linked URLs, screenshots, named competitors?
- **Who is the audience** - a procurement panel reads differently than a design-conscious consumer or a recruiter. The audience picks the aesthetic, not personal taste.
- **What quiet constraints override aesthetics** - accessibility-first, public-sector, regulated industry, kids' product.

State the read in one line before generating anything, e.g. "Reading this as: B2B SaaS landing for technical buyers, Linear-style minimalist, Tailwind + Geist + restrained motion." If the read is genuinely ambiguous, ask exactly one clarifying question - never a list of questions - and only when it would change the direction. Otherwise declare the read and proceed.

Check the project root for a `DESIGN.md` file before improvising a palette or type system. It's a plain-markdown design-system document (see `references/design-systems.md`) that some projects keep specifically so agents build consistent UI; if one exists, it is the source of truth over anything in this skill. If a project would clearly benefit from one and doesn't have it (recurring UI work, an established brand), offer to create one from the delivered UI rather than re-deriving the system from scratch on every task.

Do not default to: purple/blue AI gradients, a centered hero over a dark mesh, three equal feature cards, generic glassmorphism everywhere, Inter as the display font, infinite looping micro-animations on every element. These are the model's defaults, not decisions - reach past them deliberately.

## 1. Set three dials from the read

Every layout, motion, and density call below is gated by these. Baseline is `8 / 6 / 4`; adjust from the design read, don't ask the user to hand-tune numbers.

- **DESIGN_VARIANCE** (1 = perfectly symmetric, 10 = artsy/chaotic) - calm/editorial briefs sit around 5-6, playful/Awwwards briefs at 9-10, trust-first/regulated at 3-4.
- **MOTION_INTENSITY** (1 = static, 10 = cinematic) - lower for regulated/accessibility-critical work, higher for premium consumer and agency work.
- **VISUAL_DENSITY** (1 = airy/gallery, 10 = packed/cockpit) - dashboards and data-dense product UI run higher; marketing pages run lower.

## 2. Pick a real design system or an honest aesthetic, never both pretend-mixed

If the brief matches an ecosystem with an official design system - Fluent for Microsoft-adjacent enterprise, Material for Google-flavored product, Carbon for IBM-style B2B, Polaris for Shopify apps, Atlaskit for Atlassian-style tools, Primer for GitHub-adjacent devtools, GOV.UK Frontend / USWDS for public-sector, Radix or shadcn/ui for a modern React app you own the components of - install and use the *official* package rather than hand-rolling its look. One system per project; never mix two component libraries' primitives in the same tree. See `references/design-systems.md` for the full map and install commands.

If the brief is an aesthetic rather than a system (glassmorphism, bento, brutalism, editorial, dark-tech, kinetic type), build it honestly with native CSS/Tailwind and say in comments what's borrowed inspiration versus an official pattern - there is no npm package that owns "Apple-style glass."

## 3. The guardrails that catch the most AI tells

These are the highest-value checks - the full exhaustive list is in `references/ai-tells.md` and the ship-time checklist is in `references/pre-flight-checklist.md`. Run the full checklist before calling any UI work done.

- **Em dash is completely banned**, everywhere on the page - headlines, eyebrows, pills, body, quotes, buttons, alt text. Not "used sparingly" - zero. Use a period, comma, or plain hyphen instead. This is the single most common tell and the easiest to self-check for.
- **One accent color, one corner-radius system, one light/dark theme, for the entire page.** No section quietly flips to a different palette, radius scale, or inverted theme mid-scroll.
- **No three-equal-cards feature row.** It's the single most recognizable AI layout. Reach for a 2-column zigzag, asymmetric grid, or a different composition entirely.
- **No "eyebrow" (small uppercase micro-label) above every section heading.** Cap it at roughly one per three sections; most sections need nothing above the headline.
- **Hero discipline**: headline ≤ 2 lines, subtext ≤ 20 words, one primary CTA + at most one secondary, everything visible without scrolling. No trust micro-strip, pricing teaser, or feature bullets crammed into the hero - those get their own section below it.
- **Every CTA is checked for contrast** (WCAG AA, no white-on-white or unreadable ghost buttons) **and never wraps to two lines.** No two CTAs on the page share the same intent under different words ("Get in touch" and "Let's talk" is one intent, pick one label).
- **No fake content**: no "John Doe" / generic avatars / "Acme Inc" / suspiciously round numbers (`99.99%`, `50%`) / filler verbs ("elevate", "seamless", "revolutionize"). Invent specific, plausible names and numbers instead.
- **No div-built fake screenshots.** If a product preview is needed, generate a real image, use a real screenshot, or build an actual small live component - never simulate a UI out of styled rectangles.
- **Real images, not placeholders-as-final.** Prefer an available image-generation tool first; failing that, real photo sources (`picsum.photos/seed/<descriptive-seed>/w/h` or provided brand assets) over hand-rolled decorative SVGs or a text-only page pretending to be minimalist.
- **Re-read every visible string before shipping.** Flag anything grammatically broken, oddly wordy, or that reads like an LLM trying to sound thoughtful, and rewrite it plainly.

## 4. When the work is a highly visual build (hero, landing page, portfolio, brand site)

If an image-generation tool is available and the task is genuinely about visual quality (not a bug fix or a task with a precise design system already given), generate the design as reference images *before* writing code: one clear, large, section-specific image per section rather than one compressed board covering everything - compressed multi-section boards make text, spacing, and buttons unreadable and impossible to extract from. Deeply analyze each generated image for text, typography, spacing, color, and component logic before implementing, regenerate a section as a fresh image rather than cropping an old one when it needs more clarity, and keep implementation faithful to what the images show rather than drifting back into a generic coded layout once you start writing code. Skip this image-first step for structural/technical tasks or when the user already supplied a precise design system.

## 5. Reviewing existing UI instead of building new UI

When asked to audit, review, or check accessibility/compliance on UI that already exists rather than build new UI, apply the checklist in `references/pre-flight-checklist.md` and the tells in `references/ai-tells.md` against the given files, and report findings in a terse `file:line` format rather than prose.

## 6. Before calling it done

Run the full checklist in `references/pre-flight-checklist.md`. If a single item can't honestly be ticked, the work isn't done - fix it before delivering, don't note it as a caveat.
