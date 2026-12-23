# Consolidation playbook - templates and refactor mechanics

Depth for the gardener's Phase 2 (digest) and Phase 5 (consolidate). The SKILL
routes here when touching PRIORITIES.md or executing a structural refactor.

## PRIORITIES.md structure

`PRIORITIES.md` is the user's short list of what matters now, in their words. It
is not a status board: each priority's state lives in its project README's
`## Current state`, and history in `notes/garden-log.md` and git.

```markdown
# Priorities

<one-line purpose>

## My priorities
<!-- Owned by the user -->

1. <priority in the user's words> - [project](projects/<slug>/README.md)
```

The user may add their own time-boxed section (for example a quarter or a
holiday focus). Treat it like `## My priorities`. There are no agent-maintained
sections.

### Rules

1. Keep the heading exactly `## My priorities`; setup checks parse it.
2. You may only tick an item off or mark it done, and add or fix the link to its
   project README.
3. Never add status prose, dates, timestamps, watch lists, digests or new
   sections.
4. Never reword, reorder or remove the user's items without their say-so.
5. Flag an item that looks stale or finished in the run report and on
   the board, not in the file.
6. Keep the file to three to seven items and under about 250 words. If it has
   grown past that, flag it for the user rather than trimming their items.

## Phase 5 refactor mechanics

### 5a. Detect duplication

Clusters where 2+ files cover the same domain:

```bash
# Illustrative - adapt to what you find
rg -l "data flow|warehouse|connections" projects/ notes/ .agents/skills/ AGENTS.md
```

Signs of duplication:
- Same mental model in a project README and a notes doc
- AGENTS.md listing three docs that all say "start here"
- A skill that only links outward to workspace files with no bundled content
- Narrative prose inside what should be an ops runbook
- Empty or stub project folders after content moved elsewhere

### 5b. Plan the refactor (before deleting anything)

Write the plan in scratch notes:

| Current (remove/gut) | Canonical home | Action |
|----------------------|----------------|--------|
| `projects/foo/onboarding.md` | `.agents/skills/foo-expert/SKILL.md` | Migrate narrative, delete source |
| `notes/dated-connections.md` narrative | skill `references/connections-runbook.md` | Split ops from architecture |
| `projects/foo/README.md` overview | Thin index only | Gut duplicate prose |

Get the end state clear before moving files.

### 5c. Execute consolidation

1. **Create or extend the canonical skill** - mental model, decision tree, agent instructions, bundled `references/`
2. **Migrate content** - move reference material into `references/`, not duplicated
Preserve user-curated collection and topic overviews, membership, order and prose throughout this procedure.

3. **Slim what remains** - runbooks to commands only, READMEs to indexes
4. **Delete legacy** - remove superseded files; no stubs
5. **Update AGENTS.md** - single pointer per domain (root and project-level as needed)
6. **Fix all inbound links** - grep for old paths across the workspace

For skill-authoring conventions, read `write-a-skill/SKILL.md` if present.

**Commit:** `garden: consolidate [domain]` (one per domain; can be multiple)

### 5d. Light structural fixes

Only after consolidation, or when trivial:
- Missing README.md in an active project folder - create a thin index
- Obviously dead content with no value - move to `archive/` or delete
- Broken internal links - fix
- Formatting that actively harms readability

Don't go hunting for format violations. Fix what the consolidation sweep surfaced.

**Commit:** `garden: tidy [what]`

## Exemplar: what "proper gardening" looks like

Picture a long AI session that produced scattered knowledge about a data platform
across onboarding docs, project READMEs, connection notes and AGENTS.md pointers.
The right outcome:

- **One canonical skill** (`.agents/skills/<domain>-data-expert/`) with mental model, decision tree, and bundled `references/` - portable, self-contained, transferable
- **Legacy removed** - duplicate onboarding doc, redundant project folder content, narrative duplicated in runbooks
- **Runbook slimmed** to ops only (credentials, commands, troubleshooting) - no "how data works" prose
- **AGENTS.md updated** to a single pointer, not five
- **No backwards compatibility** - no stubs, no "see also the old doc", no parallel copies

That is the remit. Not small formatting fixes. Not missing README stubs.
**Structural refactors that make the brain simpler and more powerful.**
