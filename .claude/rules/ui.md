## One look, and its command

- What a page gains, its command gains, or the pull request says why not:
  `docs/cli/pages.md` pairs them.
- The same thing looks the same on every page. Use these, as other pages do, in the
  builder too: its `nb-` classes are old copies. None fits: say so and ask the owner.

  | For | Use |
  | --- | --- |
  | A page's title and buttons | `page_head` |
  | A section's title; a group's | `h2`; `h3`, unstyled |
  | A list | `table` or `cards`, with their controls |
  | A button | `.btn`, never `nb-button`; beside the main one `ghost`; in a row of controls `sm`; one that deletes `danger` |
  | An icon alone; an action in a sentence | `.icon-btn`; `.linkish` |
  | One of a few views; a filter | `.seg-toggle`; the controls' pills and menus |
  | One of a list; a model | a `select`, which `controls.js` draws; `model-picker.js` |
  | A dialog; a message | `dialog.std-how`, never `nb-dialog`; `nulliusNotify`, never `nb-toast` |
  | More on demand | `details` |
  | Quieter text; smaller; ids, code, commands | `.muted`; `.small`; `.mono` |
  | Larger text, a figure | none yet: ask the owner |

  `danger` and `std-how` are in `app/static/catalogue/catalogue.css`.

- New CSS only places them (grid, gap, margin, width). It sets no font, draws no
  button, takes colors from the tokens, and has no rule on a shared class, `button`
  or `h2` under a page's id. Before reporting, this prints nothing:

  ```bash
  git diff -U0 --merge-base origin/main -- app/static app/templates | grep -E '^\+.*font(-[a-z]+)?:'
  ```

## The interface, as its owner wants it

For routine interface changes, run the relevant unit and route tests and make
focused browser checks of the affected pages, interactions, themes and viewport
sizes before reporting the change. Full screenshot coverage belongs to the
nightly or explicitly requested manual `/ui-sweep`, not every UI edit. The skill
also supports `--only KEY` for a focused benchmark check.

- **Less text.** A card is its name, its counts or checks, and a warning
  only when something cannot run. What a thing is lives on its own page; in
  the builder, a tooltip at most. No legends, hints or explanations. A
  warning is one line saying what to do. Removing text beats adding it.
- **Good to know and limitations** must affect a user's choice, required action,
  or interpretation of results. Omit dependency and installation details that
  Nullius handles automatically; being technically accurate is not enough.
- **Names, not keys**: an option that does not read carries a `label`;
  acronyms in capitals. Never cut a name: it wraps.
- **Launch, run, trial, task** each mean one thing (`docs/concepts.md`). A
  count says which.
- **Generic names for groups** ("Any agent", "Every agent"), never one
  vendor's name standing for all.
- **Every choice is a card** (`tile()`, the catalogue's shape), one size per
  group. Plain values are small cards, a select past five. Settings of
  several chosen things are sub-tabs. A notice is a toast.
- **A set the user fills** (their providers, keys) is a select at any size.
- **A delete that lists or selects** asks in a dialog. A delete that is one
  line of yes or no asks in place.
- **One step, one question; a setting sits with what it changes.** Dataset:
  which tasks. Setup: how it answers - the selected version's procedure by default, the
  agents or Modules that fit, the checks - and their settings. Where:
  machines, local or container, the yes to running unsandboxed.
- **Fair by construction**: a setting one agent offers, every agent whose
  upstream has it offers too. Examples are never offered as choices.
- No em dashes, no invented numbers, no proof dates or models on a page, no
  private links.

- Benchmark overviews show the procedure directly. Group simple option values inline; retain descriptions
  and prerequisites for complex values. A single dataset is a fixed value, not a
  selector with two equivalent choices.

- Shared participant settings appear once and apply to Original too. Keep only
  participant-specific settings in its tab; never label custom-only settings “Every”.
- New recipes use the selected version's procedure, or its first upstream agent, when available.
  Explicit participant choices and saved drafts keep their selections.

- Collapsible content uses the shared thin chevron and sliding transition in
  `app/static/disclosures.js`; navigation groups use the same animation. Respect
  reduced motion and keyboard activation. Filter menus and popovers are separate.
- **One icon, one meaning.** A new kind of thing gets its own icon, never a
  neighbour's. Icons are symbols of `app/templates/_icons.svg`, drawn on its
  24 grid without their own stroke or fill, and used with
  `<use href="#i-name">`. A page draws no icon of its own.

- Catalogue Add actions share one dialog with the entry type preselected from the page. Keep generated prompts short and refer to import skills instead of duplicating their instructions.
