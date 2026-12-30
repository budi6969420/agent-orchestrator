# AI design tells - forbidden by default

Every rule here has an override: if the brief *explicitly* asks for the pattern, or it's the only honest way to serve a real constraint, it's allowed. What's banned is reaching for these as the default because they're the model's habit.

## Color and surfaces

- No neon/outer glows by default - use inner borders or subtle tinted shadows instead.
- No pure black (`#000000`) - use off-black, zinc-950, or charcoal.
- No oversaturated accent colors - desaturate to blend with neutrals.
- No "AI purple/blue glow" as the default accent or button treatment.
- **Premium-consumer palette ban**: for cookware/wellness/artisan/luxury/DTC-home briefs, don't default to warm beige/cream backgrounds + brass/clay/oxblood/ochre accents + espresso-dark text - it's the single most recognizable palette in this category. Rotate among alternatives instead: cold luxury (silver/chrome/smoke), forest (deep green/bone/amber), black-and-tan, cobalt+cream, terracotta+slate, olive+brick+paper, or pure monochrome with one saturated pop. Don't reuse the same alternative twice in a row either.
- One accent color, applied identically across every section of the page.
- One corner-radius system for the whole page (all-sharp, all-soft, or all-pill), unless a documented per-component rule is followed everywhere.

## Typography

- Don't default to Inter for display type - it's acceptable when the brief explicitly wants neutral/standard/Linear-style, or the site is public-sector/accessibility-first.
- No oversized H1s that just shout - control hierarchy with weight and color, not raw scale.
- No mixed-family emphasis inside a headline (injecting a random serif word into a sans headline or vice versa) - use italic or bold of the *same* family to emphasize a word.
- Italic display type with a descender letter (`y g j p q`) needs `leading-1.1`-or-looser plus reserved bottom padding, or the descender clips.

## Layout and composition

- No three-equal-column feature card row - it's the most recognizable AI layout; use a 2-column zigzag, asymmetric grid, or a different composition.
- No centered hero once variance is above low - prefer split-screen, left-aligned-content/right-asset, or asymmetric whitespace (centered hero is fine for manifesto/launch-announcement briefs where the message *is* the design).
- No "eyebrow" (small uppercase tracked micro-label) above every section heading - cap at roughly one per three sections; most section headlines need nothing above them.
- No section-numbering eyebrows (`00 / INDEX`, `001 · Capabilities`) or pagination labels (`01 / 4`) on things a viewer can already count.
- No "left big headline + right small floating explainer paragraph" as a section header - stack them vertically instead, unless the right column carries a real visual/interactive element.
- No 3+ consecutive sections using the same image+text-split (zigzag) layout - break the pattern with a full-width section, a stack, a bento grid, or a different family entirely.
- No layout family reused twice on one page - a page with 8 sections should use at least 4 different layout families.
- Bento grids get exactly as many cells as there's content for - no empty filler cell in the middle or end - and need at least 2-3 cells with real visual variation (image, gradient, pattern), not all white-on-white text tiles.
- No crosshair/hairline grid lines used purely as decoration - only when they organize real content.
- No vertical rotated text ("INDEX OF WORK, 2018-2026" rotated 90°) unless the brief is genuinely agency/Awwwards/experimental and it serves a real compositional purpose.

## Hero and CTAs

- Hero headline ≤ 2 lines, subtext ≤ 20 words and ≤ 4 lines, primary CTA visible without scrolling.
- Hero top padding capped (roughly `pt-24`/6rem at desktop) - more and the content reads as floating, not intentional.
- Max 4 text elements in the hero (an eyebrow-or-brand-strip, headline, subtext, CTAs) - no trust micro-strip, pricing teaser, or feature bullets crammed in; those get their own section directly below.
- No version labels in the hero (`V0.6`, `BETA`, `INVITE-ONLY`) unless the brief is genuinely about a launch.
- Every CTA passes a contrast check (WCAG AA, no white-on-white or unreadable ghost buttons over photos) and never wraps past one line - shorten the label or widen the button, don't cap its width.
- No two CTAs sharing the same intent under different words ("Get in touch" / "Let's talk" / "Contact us" are one intent - pick one label and use it everywhere on the page).
- "Trusted by / Used by" logo walls live directly below the hero, never crammed inside it, use real SVG logos (Simple Icons, devicon, or a generated monogram for invented brands) rather than plain text wordmarks, and print nothing but the logo - no category label underneath.

## Content and copy

- No generic placeholder names ("John Doe", "Sarah Chan") or generic user-icon avatars - use specific, plausible names and real or generated photo placeholders.
- No suspiciously round or fake-perfect numbers (`99.99%`, `50%`) - use organic, specific-looking data, or explicitly label mock data as mock.
- No startup-slop invented brand names ("Acme", "Nexus", "Flowbit") - invent something that sounds like it could be real.
- No filler marketing verbs ("elevate", "seamless", "unleash", "next-gen", "revolutionize") - use concrete verbs.
- No "Quietly in use at / Quietly trusted by" style performative-humble headers - use plain language or skip the heading.
- No mock-poetic section labels ("Field notes", "On our desks", "Loose plates") - use plain functional labels or skip them.
- No locale/time/weather strips ("LIS 14:23 · 18°C") unless the brief is genuinely about a globally-distributed or place-focused brand.
- No scroll cues ("Scroll to explore", an animated mouse-wheel icon) - if they're at the hero, they already know what scrolling is.
- No decorative colored status dots on nav items, list rows, or badges, unless the dot conveys real semantic state and appears sparingly.
- Re-read every visible string before shipping and rewrite anything grammatically off, unclear, or that reads like an LLM trying to sound thoughtful.

## The em dash

Completely banned, everywhere visible on the page: headlines, eyebrows, pills, body copy, quotes, attribution, captions, buttons, alt text. Not "used sparingly" - zero. Rewrite with a period, comma, colon, or parentheses instead. Date/number ranges use a plain hyphen too (`2018-2026`, not an en dash). This is the single most common and most self-checkable AI tell - if a single em dash makes it onto the page, treat the work as not done.

## Fake UI and images

- No div-built fake product screenshots (fake task lists, fake terminals, fake dashboards made of styled rectangles) - use a real screenshot, a generated image, an actual mini live component, or skip the preview.
- No fake version footers inside fake screenshots (`v0.6.2-rc.1`, "last sync 4s ago").
- No hand-rolled decorative SVG illustrations as a default - use an icon library (Phosphor, HugeIcons, Radix Icons, Tabler; Lucide only on explicit request) for icons, and real or generated imagery for anything larger.
- No pills or caption overlays on photos (`Plate · Brand 02`, `Field notes - journal`) and no pretentious photo-credit captions on stock/placeholder images - either let the image speak or add one plain caption below it.
- No version-stamp footers (`v1.4.2`, `Build 0048`) on marketing/landing pages - that's devtool furniture.
- Even a minimalist or editorial page needs a couple of real images - a pure-text page is incomplete work, not restraint.

## Content density

- Default section shape: a short headline (≤ 8 words), a short sub-paragraph (≤ 25 words), and one visual asset or CTA - anything more needs a reason.
- No 20-row data tables or long bulleted lists on a marketing page - use top highlights plus a "view all" link, a card grid, tabs, or a carousel instead.
- No `border-t`/`border-b` on every row of a long list or spec table - group into a few clusters with sparse dividers, or move to a card-per-item layout.
- Quotes/testimonials: max 3 lines of body, real typographic quote marks, attribution as name + role (+ company), never name-only.

## Theme and motion

- One theme (light, dark, or auto) for the entire page - no section quietly inverts to the opposite mode mid-scroll, except a single deliberate full-page theme-switch device if the brief explicitly calls for one.
- Every animation needs a one-sentence justification (hierarchy, storytelling, feedback, or state transition) - "it looked cool" isn't one; drop animations you can't justify that way.
- If motion is claimed (a high motion dial, an animated hero), it has to actually animate - a static page claiming heavy motion is broken, and so is a half-built animation with jumpy entrances or missing cleanup.
- Wrap animated content for `prefers-reduced-motion` whenever motion intensity is more than minimal.
- Never mix GSAP/Three.js with a React motion library (e.g. Motion/Framer Motion) in the same component tree - they fight over frames.
