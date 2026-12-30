# Pre-flight checklist

Run this before calling any UI work done, and before reviewing someone else's. If a box can't be honestly ticked, the work isn't finished - fix it, don't footnote it. Details behind each item are in `ai-tells.md` and `design-systems.md`.

**Read and setup**
- [ ] Declared a one-line design read (page kind, audience, vibe, system/aesthetic direction) before generating anything.
- [ ] Dial values (variance/motion/density) are reasoned from the brief, not silently left at baseline.
- [ ] Checked for an existing project `DESIGN.md` and used it as the source of truth if present.
- [ ] Picked one design system (or one honest aesthetic) - never two component libraries mixed in the same tree.

**The non-negotiable one**
- [ ] Zero em dashes anywhere visible: headlines, eyebrows, pills, body, quotes, attribution, captions, buttons, alt text.

**Consistency locks**
- [ ] One theme (light/dark/auto) for the whole page, no section inverts mid-scroll.
- [ ] One accent color used identically across every section.
- [ ] One corner-radius system applied consistently.
- [ ] If a serif is used, it's not Fraunces or Instrument Serif without explicit brand justification, and it's different from your last serif choice.
- [ ] If this is a premium-consumer brief, the palette is not the beige+brass+oxblood+espresso default, and differs from your last premium-consumer palette.

**Hero and CTAs**
- [ ] Hero fits the viewport: headline ≤ 2 lines, subtext ≤ 20 words/≤ 4 lines, CTA visible without scrolling.
- [ ] Hero top padding isn't excessive (content doesn't float halfway down the viewport).
- [ ] Hero has at most 4 text elements and no trust strip/pricing teaser/feature bullets stuffed into it.
- [ ] Every CTA passes a contrast check and never wraps past one line.
- [ ] No two CTAs share the same intent under different labels.
- [ ] Logo wall sits below the hero, uses real SVG logos, and prints nothing but the logo.

**Layout rhythm**
- [ ] Eyebrow count is roughly one per three sections, not one above every heading.
- [ ] No "big headline + floating side paragraph" section header pattern.
- [ ] No 3+ consecutive sections using the same image+text-split layout.
- [ ] No layout family repeated across the page (≥4 distinct families across ~8 sections).
- [ ] Bento grids have exactly as many cells as content, no empty filler cells, and real visual variation in at least a couple of cells.
- [ ] Long lists (>5 items) use a card grid, tabs, carousel, or grouped chunks - not a plain bulleted or bordered-row list.

**Content**
- [ ] Every visible string re-read for grammar and tone; nothing reads as AI-hallucinated or forced.
- [ ] No generic names/avatars, suspiciously round numbers, invented "Acme"-style brand names, or filler marketing verbs.
- [ ] No version labels, scroll cues, locale/weather strips, decorative dots, or version-stamp footers unless the brief specifically calls for them.
- [ ] Quotes are ≤ 3 lines with clean attribution.

**Images and icons**
- [ ] No div-built fake screenshots - real screenshot, generated image, live component, or nothing.
- [ ] Real images used (generation tool first, then real/seeded photo sources) rather than hand-rolled decorative SVGs or a text-only page.
- [ ] Icons come from an actual icon library, not hand-rolled SVG paths.

**Motion and accessibility**
- [ ] Every animation has a one-sentence justification; nothing animates "because it looked cool."
- [ ] If motion is claimed, it's actually visible; nothing is half-built or missing cleanup.
- [ ] Reduced-motion is respected wherever motion intensity is more than minimal.
- [ ] Dark mode (if used) is actually tested, not just token-defined.
- [ ] Mobile collapse behavior is explicit for every multi-column layout.

**Sign-off**
- [ ] Nothing on this list was skipped because it seemed minor - a single failing box means the work isn't done yet.
