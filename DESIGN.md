# HelloChusquis design system

## Direction

HelloChusquis is an **operate** surface, not a marketing page. The first screen is the work menu: a quiet workspace shell that answers "what is connected, what can I open, what happened before". Chrome is deliberately scarce — hairline dividers, flat surfaces, one brand colour — so the data carries the weight.

There is no landing hero, no feature grid, no testimonial band, no terminal mock. The only brand device beyond the logo is the amber **Open agent** action, and it appears once.

## Color

Two appearances only: **Black** (default) and **White**. A single toggle in the header switches them; there is no appearance panel, swatch list, or theme picker.

### Black (default)

- Page: `#0A0A0B`
- Surface: `#111113`
- Secondary surface: `#17171A`
- Tertiary surface: `#202024`
- Hairline: `#26262B` (soft `#1B1B1F`)
- Ink: `#F4F4F2`
- Muted ink: `#9C9CA4` · dim ink: `#82828C`
- Brand amber: `#F5A623` · amber ink on amber: `#17130A`
- Success `#3FD69C` · error `#E4736E` · info `#74A0E4`

### White

- Page: `#FAFAF8`
- Surface: `#FFFFFF`
- Secondary surface: `#F3F3EF`
- Tertiary surface: `#E8E8E2`
- Hairline: `#DEDDD6` (soft `#EBEBE5`)
- Ink: `#16181A`
- Muted ink: `#55595E` · dim ink: `#6B6F75`
- Brand amber stays `#F5A623`; amber **text** drops to `#8A5604` so links stay legible on light surfaces
- Success `#177A50` · error `#B0403B` · info `#3A5F93`

Amber is a **role**, not a decoration. It marks the single primary action, the focus ring in Black, and nothing else. No gradients, no glow, no coloured washes beyond a 12–16% amber wash for selection.

## Type

- Interface: system UI stack (`-apple-system`, `SF Pro Text`, `Segoe UI`, Roboto, …)
- Code and data: `SF Mono` / Menlo / Consolas monospace stack
- Body 14px / 1.5; workspace title 30px with tight negative tracking; eyebrow labels 11px uppercase at `.08em`

No webfonts. No display face. Hierarchy comes from size, weight, and colour only.

## Layout

**Workspace shell (the main menu).** A 52px header (logo, connection state, theme toggle), a 236px left navigation column (`Chat`, `Providers`, `History`, plus a live provider-status footer), and a single content column. Navigation switches between three views in place — no page transitions, no routing.

**Agent app.** The same 52px header, a 252px provider/summary sidebar, a flat message canvas, and a pinned composer with a model bar beneath it. The sidebar is a real sibling of the chat column, not an overlay. Pressing the logo returns to the workspace shell.

**Compact widths (≤560px).** The workspace navigation becomes a horizontal 44px row under the header; the agent sidebar becomes a drawer that is hidden until the header toggle opens it; the primary action goes full width; composer controls grow to 44px touch targets. Nothing scrolls horizontally at 390px.

## Components

- Flat surfaces, hairline borders, radii 5/7/10/14px. Shadows only on floating layers (drawers, menus, palettes).
- Controls: 32px icon buttons, 44px primary actions, quiet hover states that shift one step of surface.
- Primary action is amber fill with dark ink; every other action is text or a flat surface.
- Lists are rows with a leading icon, a title, a note, and a trailing value — no card chrome, no elevation.
- Empty states are one muted sentence, never an illustration or a spinner wall.
- The marketplace keeps its catalog grid and install/uninstall states.

## Motion

140ms transitions on `cubic-bezier(.32,.72,0,1)`, limited to control state, hover, and disclosure. No scroll reveals, no entrance choreography, no animated gradients. `prefers-reduced-motion` collapses everything to 0.001ms.

## Accessibility

Visible 2px focus ring, semantic landmarks (`header`/`nav`/`main`/`aside`), labelled controls, `aria-current` on the active navigation item, `aria-expanded` on the sidebar toggle, and no state communicated by colour alone. Primary controls are 44px; pointer targets are never smaller than 28px.
