# GoodGlass brand standards

Deep water, still glass. The photos bring the colour; GoodGlass is the calm, dark sea they sit in. Premium by
restraint: few colours, one typeface, lots of space, nothing shouting. See it all on one page in
[brand/brand-sheet.html](brand/brand-sheet.html).

## The mark

[brand/goodglass-mark.svg](brand/goodglass-mark.svg): a lens (a dark disc with a pale glass rim and one glint of light)
looking out at a wave breaking on sand.

- Use it as it is: don't recolour, stretch, outline or add effects. It has its own dark disc, so it sits on any
  background.
- Smallest size 16 px (the favicon). Leave clear space of a quarter of its width around it.
- App icons come from it: `scripts/make_icon.py` renders `webui.ico` and `installer/mac/icon.png`.

## The wordmark

**Good**Glass: "Good" in Manrope SemiBold (600) in Foam, "Glass" in Manrope Light (300) in Lagoon highlight. One word,
capital G twice, never "Good Glass" or "GOODGLASS". The mark sits to its left, its height about 1.5 times the cap height.

## Colours

| Name | Hex | Used for |
| --- | --- | --- |
| Abyss | `#0B1215` | The page background |
| Deep | `#111C20` | Panels, the header, the action bar |
| Reef | `#172629` | Raised surfaces: cards, buttons |
| Current | `#243A40` | Lines and borders |
| Foam | `#E8EEEC` | Text |
| Mist | `#8EA4A6` | Quieter text: notes, labels |
| Lagoon | `#3AAFB9` (highlight `#62C9D1`) | The one accent: the main button, the current tab, focus, links |
| Kelp | `#14606A` | Deep accent: gradients, selected backgrounds |
| Seaglass | `#5DC98F` | Keep and Pick |
| Sunlit sand | `#E3C27A` | Stars, the composition overlay, warnings |
| Sand | `#D9C49F` | Warm detail in the mark |
| Shell | `#EBD9C9` | Soft warm highlights ("Worth trying") |
| Coral | `#E46F5F` | Reject, delete, ticked-to-remove |
| Stage | `#0D0D0D` | Around a photo: neutral, so its colours can be judged |

- One accent per screen: Lagoon. Seaglass, Sunlit sand and Coral mean something (keep, stars, remove); don't use them
  for decoration.
- Text on Lagoon is dark (`#04191C`), and on Coral too (`#2A0D09`), not white. The "Keep" and "Best" labels are white on a
  darker Seaglass (`#25805A`), so small text is readable.
- The page's colours live in the `:root` variables at the top of `webui.html`; use the variables named for a job
  (`--panel`, `--accent`, `--danger`), not new hex values.

## Type

Manrope (SIL Open Font License, `fonts/Manrope.ttf`, served by the app so nothing loads from the web), weights 300 to
700. Four sizes: 22 px titles, 16 px headings, 14 px text, 12 px notes; two weights in the app, 400 and 600. No all caps.
Numbers that change (counts, the activity meter) use tabular figures.

## Interface

- Spacing steps are 4, 8, 12, 16, 24, 32 and 48 px (`--s1` to `--s7`). Buttons and fields are 36 px high.
- Icons are line icons from the set at the top of the page (24 px grid, 1.6 px stroke), never emojis.
- One filled Lagoon button per screen: the next thing to do. Removing things is Coral, and sits apart at the right.
- An empty page says why it's empty and what to do next.
- Few top-level places: Search, Cull, People, Tidy up. Everything occasional goes in the ⚙ menu.
- Show actions when they can be used (the action bar's buttons appear once something is ticked).
- Every button has a short tooltip saying what it does, and its keyboard shortcut when it has one.
- Glass, lightly: the header, action bar and menus may blur what's behind them; panels are flat, with 1 px Current borders and
  6 to 16 px corners.
- Motion is small and quick, and stops for people who ask their system for reduced motion.

## Words

Plain, short, friendly; say what happens ("Copies to E:\Photos. Nothing on the card is changed."). Never blame the
photographer: tips say what a photo does and what's worth trying.
