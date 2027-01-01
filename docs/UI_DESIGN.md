# Keep interface foundations

Viewers need to see what may leave their Plex or Jellyfin library and decide whether to protect it.
Owners also need to scan operational data and make deliberate changes.
Use the existing Keep mark and light and dark palettes on both surfaces.

## Shared styles

Define shared geometry and timing in `static/keep-ui.css`. Use `keep-theme.css`
for appearance overrides and `keep-shell.css` for signed-in layout. Keep
page-specific behavior in its owning stylesheet.

| Purpose | CSS variables | Default |
| --- | --- | --- |
| Spacing | `--space-1` through `--space-8` | 4 to 32px in 4px steps |
| Caption, label, body | `--text-caption`, `--text-label`, `--text-body` | 13, 14, 16px |
| Section and page titles | `--text-section`, `--text-page` | 20, 28px |
| Badge, control, panel, dialog corners | `--radius-badge`, `--radius-control`, `--radius-panel`, `--radius-dialog` | 6, 10, 16, 20px |
| Touch targets and fields | `--target-size`, `--control-height` | 44, 48px |
| Feedback and dialogs | `--motion-fast`, `--motion-dialog`, `--ease-out` | 160ms, 200ms, ease out |

Keep labels close to their controls. Leave more space between groups.
Use tabular numerals for changing counts. Use `--shadow-panel` and
`--shadow-dialog` for elevation when a surface needs depth.

## Interaction conventions

- Reserve filled amber for the main action in a group. Give secondary choices
  less emphasis. Keep permanent deletion distinct and preserve confirmation.
- Give keyboard focus a visible outline using `--focus`. Respect reduced motion.
  Communicate selection with text or an underline as well as color.
- Keep Leaving and Kept available throughout the signed-in shell. Show counts
  on browse pages where the data is available. Never fetch a library just to
  populate navigation counts.
- Only show Library when the user can delete media and has a library grant.
  Enforce access independently on the server.
- At 700px and below, place navigation beneath the brand and account button.
  Check keyboard order, narrow screens, large counts and both appearances.
