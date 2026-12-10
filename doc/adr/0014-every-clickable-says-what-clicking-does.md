# 14. Every clickable says what clicking does

Date: 2026-12-10

## Status

Accepted

## Context

Much of the Podium is clickable without looking it: a milestone card's title and id open its sheet, the card itself expands to its stories, a priority pill opens a priority menu, an id in the activity feed scrolls the map to that milestone. Some of these had no hover text, others had one that only restated the label ("Nice to have", "Assign subagent"), and a pill's own title inside a button hid the button's. A reader had to click to learn what a thing does.

## Decision

Every clickable element carries a `title` saying what clicking it does: a click hook the page's click or change listeners act on (`data-open`, `data-reveal`, `data-prio-pick`, …), every link, button and `<summary>`, and anything with `tabindex` or `role="button"`.

- The text starts with a verb, says the outcome, and names the item when that is cheap: "Open M2's details", "Show M2 on the map", "Change M2's priority", "Set M2 to Must have". Keep it to about eight words.
- Titles go through `esc()`; `hint(text)` writes the attribute, and `openHint(id)` and `showOnMap(id)` cover the two most common outcomes.
- A disabled control that stays visible says why it can't be used ("M2 is building: stop it first").
- A button holds no element with its own title, so the button's hover text is the one shown; `untitled()` strips the inner pills' titles.
- A checkbox or radio can take its hover text from the `<label>` around it.
- The domain story button keeps its styled `data-tip-title` tooltip in place of a `title`, so it doesn't show two tooltips.

`tests/test_hover_hints.py` holds this: it fails on any template in `podium.html` that renders a clickable without hover text, reading the hooks from the listeners so a new hook is covered without editing the test, and on any clickable without a title in the rendered hostile and sample runs.

## Consequences

- Hovering anything on the page tells you what a click will do before you click.
- A new click hook, link or button needs a title in the same change, or the test fails.
- Hover text is not shown on touch screens, so it explains things and is never the only place a needed fact appears.
