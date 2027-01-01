# ADR 0012: macOS window is a small frameless card on top

- Status: Accepted
- Date: 2027-01-02
- Task: [視窗縮成桌面小卡，拿掉標題列](https://app.notion.com/p/448df30cc71c81cfb888f6ed5952970e)
- Changes: the window size and chrome in [ADR 0011](0011-macos-window-app.md). Its lifecycle decisions stay in force.

## Context

The first macOS window opened at 380×560, could not shrink below 320×420, and needed scrolling to show three providers. The goal is a small display that stays on the desktop and can be read at a glance.

## Decision

- Open a 208×176 window with a 160×96 minimum, no title bar, and no close button. The system close button covers the first provider name at this size. Cmd+W and Cmd+Q close the window.
- Keep the window above other windows by default. It covers what is underneath; the owner accepted this trade-off.
- Move the window with AppKit's `performWindowDragWithEvent:` from a local event monitor. pywebview 6.2.1's `easy_drag` places the window above the screen when it is pulled past the top edge. This still needs no JS bridge.
- Render the card from the existing view model. CSS container queries in em choose the level of detail, so larger text reduces content instead of overlapping.
- Small viewports use the card in a browser too. Wider viewports keep the existing Dashboard.

## Consequences

Settings and the refresh button are hidden at the default size and appear as the window grows. Before any provider is enabled, the card shows settings at every size so first use is not a dead end. Dragging starts anywhere on the card, so selecting text with the mouse is not available in the app window. Upgrading pywebview requires checking frameless resize, drag, and Cmd+W again.
